from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path

import cv2
import numpy as np
import pymupdf as fitz
from PIL import Image

from vietsub_kit.models import BBoxPt, PageInfo, TextBlockRecord

CLEAN_DPI = 300
SOLID_BG_STD_THRESHOLD = 5.0


def _load_page_analysis(ws_dir: Path, doc: fitz.Document) -> dict[int, PageInfo]:
    analysis_path = ws_dir / "01_Page_Analysis.json"
    pages_map: dict[int, PageInfo] = {}
    if analysis_path.exists():
        raw = json.loads(analysis_path.read_text(encoding="utf-8"))
        for item in raw.get("pages", []):
            pinfo = PageInfo.from_dict(item)
            pages_map[pinfo.page_number] = pinfo

    for idx in range(len(doc)):
        pno = idx + 1
        if pno not in pages_map:
            rect = doc[idx].rect
            pages_map[pno] = PageInfo(
                page_number=pno,
                width_pt=float(rect.width),
                height_pt=float(rect.height),
                rotation=int(doc[idx].rotation),
                page_kind="VECTOR",
                is_spread=rect.width > rect.height * 1.25,
                protected_mockup_zones=[],
            )
    return pages_map


def _load_blocks_by_page(ws_dir: Path) -> dict[int, list[TextBlockRecord]]:
    boxes_path = ws_dir / "layout_boxes.json"
    by_page: dict[int, list[TextBlockRecord]] = {}
    if not boxes_path.exists():
        return by_page
    raw = json.loads(boxes_path.read_text(encoding="utf-8"))
    for item in raw.get("blocks", []):
        rec = TextBlockRecord.from_dict(item)
        by_page.setdefault(rec.page_number, []).append(rec)
    return by_page


def _is_protected(bbox: BBoxPt, protected_zones: list[BBoxPt]) -> bool:
    if bbox.area() <= 0.0:
        return True
    cx = bbox.x + bbox.width * 0.5
    cy = bbox.y + bbox.height * 0.5
    for pz in protected_zones:
        if pz.contains(bbox, tolerance=2.0):
            return True
        if pz.x <= cx <= pz.x1 and pz.y <= cy <= pz.y1:
            return True
        if bbox.intersects(pz):
            ix0 = max(bbox.x, pz.x)
            iy0 = max(bbox.y, pz.y)
            ix1 = min(bbox.x1, pz.x1)
            iy1 = min(bbox.y1, pz.y1)
            inter_area = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
            if inter_area >= 0.45 * bbox.area():
                return True
    return False


def _clip_rect_away_from_protected(
    rect: fitz.Rect,
    page_rect: fitz.Rect,
    protected_zones: list[BBoxPt],
) -> fitz.Rect | None:
    clipped = rect & page_rect
    if clipped.is_empty or clipped.width <= 0.5 or clipped.height <= 0.5:
        return None

    for pz in protected_zones:
        pz_rect = fitz.Rect(pz.to_rect_tuple())
        inter = clipped & pz_rect
        if inter.is_empty:
            continue
        # Trim whichever edge has minimal intrusion so we never touch protected zones
        candidates: list[fitz.Rect] = []
        if pz_rect.x0 > clipped.x0:
            candidates.append(fitz.Rect(clipped.x0, clipped.y0, pz_rect.x0 - 0.5, clipped.y1))
        if pz_rect.x1 < clipped.x1:
            candidates.append(fitz.Rect(pz_rect.x1 + 0.5, clipped.y0, clipped.x1, clipped.y1))
        if pz_rect.y0 > clipped.y0:
            candidates.append(fitz.Rect(clipped.x0, clipped.y0, clipped.x1, pz_rect.y0 - 0.5))
        if pz_rect.y1 < clipped.y1:
            candidates.append(fitz.Rect(clipped.x0, pz_rect.y1 + 0.5, clipped.x1, clipped.y1))
        valid = [c for c in candidates if not c.is_empty and c.width > 1.0 and c.height > 1.0]
        if not valid:
            return None
        clipped = max(valid, key=lambda r: r.width * r.height)

    return clipped


def _pixmap_to_rgb(pix: fitz.Pixmap) -> np.ndarray:
    arr = np.frombuffer(pix.samples, dtype=np.uint8)
    if pix.n == 1:
        gray = arr.reshape(pix.height, pix.width)
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)
    if pix.n >= 4:
        rgba = arr.reshape(pix.height, pix.width, pix.n)
        return rgba[:, :, :3].copy()
    return arr.reshape(pix.height, pix.width, 3).copy()


def _zero_protected_in_mask(
    mask: np.ndarray,
    origin_x_pt: float,
    origin_y_pt: float,
    scale_x: float,
    scale_y: float,
    protected_zones: list[BBoxPt],
) -> None:
    h, w = mask.shape[:2]
    for pz in protected_zones:
        px0 = max(0, int(np.floor((pz.x - origin_x_pt) * scale_x)) - 1)
        py0 = max(0, int(np.floor((pz.y - origin_y_pt) * scale_y)) - 1)
        px1 = min(w, int(np.ceil((pz.x1 - origin_x_pt) * scale_x)) + 1)
        py1 = min(h, int(np.ceil((pz.y1 - origin_y_pt) * scale_y)) + 1)
        if px1 > px0 and py1 > py0:
            mask[py0:py1, px0:px1] = 0


def _build_stroke_mask(
    roi_rgb: np.ndarray,
    ring_median_rgb: np.ndarray,
    font_size_pt: float,
    is_icon: bool = False,
) -> np.ndarray:
    if roi_rgb.size == 0:
        return np.zeros(roi_rgb.shape[:2], dtype=np.uint8)

    diff = np.linalg.norm(roi_rgb.astype(np.float32) - ring_median_rgb.reshape(1, 1, 3), axis=2)

    if is_icon:
        # Full-footprint mask for solid or hollow badges/icons (16-26pt) so 0 ghost pixels remain
        rh, rw = roi_rgb.shape[:2]
        icon_mask = (diff > 10.0).astype(np.uint8) * 255
        if int(np.count_nonzero(icon_mask)) > 0:
            # Close interior holes (e.g., paper-colored centers inside circular badges) and dilate cleanly
            close_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
            closed = cv2.morphologyEx(icon_mask, cv2.MORPH_CLOSE, close_k)
            contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            filled = np.zeros((rh, rw), dtype=np.uint8)
            cv2.drawContours(filled, contours, -1, 255, thickness=cv2.FILLED)
            dil_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
            return cv2.dilate(filled, dil_k, iterations=1)
        # Fallback: erase full interior icon bbox cleanly (leaving 1px outer ring)
        full_box = np.full((rh, rw), 255, dtype=np.uint8)
        if rh > 2 and rw > 2:
            full_box[0, :] = 0
            full_box[-1, :] = 0
            full_box[:, 0] = 0
            full_box[:, -1] = 0
        return full_box

    gray = cv2.cvtColor(roi_rgb, cv2.COLOR_RGB2GRAY)
    stroke_px = max(5, int(round(font_size_pt * (CLEAN_DPI / 72.0) * 0.48)) | 1)
    morph_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (stroke_px, stroke_px))

    # Capture both dark strokes on light texture (blackhat) and light strokes on dark art (tophat)
    blackhat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, morph_kernel)
    tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, morph_kernel)
    contrast_resp = np.maximum(blackhat, tophat)

    _, morph_bin = cv2.threshold(contrast_resp, 22, 255, cv2.THRESH_BINARY)
    color_bin = (diff > 20.0).astype(np.uint8) * 255
    combined = cv2.bitwise_or(morph_bin, color_bin)

    dil_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    return cv2.dilate(combined, dil_kernel, iterations=2)


def _clean_residual_patch_on_vector_page(
    page: fitz.Page,
    target_rect: fitz.Rect,
    protected_zones: list[BBoxPt],
    font_size_pt: float = 10.0,
    is_icon: bool = False,
) -> None:
    margin_pt = 4.0
    clip_rect = fitz.Rect(
        target_rect.x0 - margin_pt,
        target_rect.y0 - margin_pt,
        target_rect.x1 + margin_pt,
        target_rect.y1 + margin_pt,
    ) & page.rect
    if clip_rect.is_empty or clip_rect.width < 1.0 or clip_rect.height < 1.0:
        return

    pix = page.get_pixmap(dpi=CLEAN_DPI, clip=clip_rect, alpha=False)
    if pix.width < 3 or pix.height < 3:
        return

    patch_rgb = _pixmap_to_rgb(pix)
    h, w = patch_rgb.shape[:2]
    sx = w / clip_rect.width
    sy = h / clip_rect.height

    ix0 = max(0, min(w - 1, int(round((target_rect.x0 - clip_rect.x0) * sx))))
    iy0 = max(0, min(h - 1, int(round((target_rect.y0 - clip_rect.y0) * sy))))
    ix1 = max(ix0 + 1, min(w, int(round((target_rect.x1 - clip_rect.x0) * sx))))
    iy1 = max(iy0 + 1, min(h, int(round((target_rect.y1 - clip_rect.y0) * sy))))

    ring_mask = np.ones((h, w), dtype=bool)
    ring_mask[iy0:iy1, ix0:ix1] = False
    # Exclude protected zones from border sampling as well
    prot_ex = np.ones((h, w), dtype=np.uint8)
    _zero_protected_in_mask(prot_ex, clip_rect.x0, clip_rect.y0, sx, sy, protected_zones)
    ring_mask &= prot_ex.astype(bool)

    border_pixels = patch_rgb[ring_mask]
    if border_pixels.size == 0:
        border_pixels = np.concatenate(
            [patch_rgb[0, :], patch_rgb[-1, :], patch_rgb[:, 0], patch_rgb[:, -1]],
            axis=0,
        )

    ring_median = np.median(border_pixels, axis=0).astype(np.float32)
    ring_std = float(np.max(np.std(border_pixels.astype(np.float32), axis=0)))

    interior = patch_rgb[iy0:iy1, ix0:ix1]
    if interior.size == 0:
        return

    max_interior_dev = float(
        np.max(np.linalg.norm(interior.astype(np.float32) - ring_median.reshape(1, 1, 3), axis=2))
    )
    # Already completely clean after surgical PDF text removal
    if max_interior_dev < 8.0:
        return

    hits_protected_guard = any(
        not (target_rect & fitz.Rect(pz.to_rect_tuple())).is_empty for pz in protected_zones
    )
    if ring_std < SOLID_BG_STD_THRESHOLD and not hits_protected_guard:
        fill_color = (
            float(np.clip(ring_median[0] / 255.0, 0.0, 1.0)),
            float(np.clip(ring_median[1] / 255.0, 0.0, 1.0)),
            float(np.clip(ring_median[2] / 255.0, 0.0, 1.0)),
        )
        page.draw_rect(target_rect, color=None, fill=fill_color, width=0, overlay=True)
        return

    full_mask = np.zeros((h, w), dtype=np.uint8)
    roi_mask = _build_stroke_mask(interior, ring_median, font_size_pt=font_size_pt, is_icon=is_icon)
    full_mask[iy0:iy1, ix0:ix1] = roi_mask
    _zero_protected_in_mask(full_mask, clip_rect.x0, clip_rect.y0, sx, sy, protected_zones)

    if int(np.count_nonzero(full_mask)) == 0:
        return

    patch_bgr = cv2.cvtColor(patch_rgb, cv2.COLOR_RGB2BGR)
    inpainted_bgr = cv2.inpaint(patch_bgr, full_mask, inpaintRadius=3, flags=cv2.INPAINT_TELEA)
    inpainted_rgb = cv2.cvtColor(inpainted_bgr, cv2.COLOR_BGR2RGB)

    seamless_crop = inpainted_rgb[iy0:iy1, ix0:ix1]
    buf = io.BytesIO()
    Image.fromarray(seamless_crop).save(buf, format="PNG", optimize=True)
    page.insert_image(target_rect, stream=buf.getvalue(), overlay=True)


def _resolve_vector_clean_rects(block: TextBlockRecord) -> list[BBoxPt]:
    """Use per-band or per-line sub-rects for non-rectangular blocks so icons/cards in cutouts stay untouched."""
    if block.flow_bands:
        return list(block.flow_bands)
    if block.orig_line_rects and block.bbox_pt.area() > 0.0:
        lines_area = sum(r.area() for r in block.orig_line_rects)
        if lines_area < 0.80 * block.bbox_pt.area():
            return list(block.orig_line_rects)
    return [block.bbox_pt]


def _clean_vector_or_hybrid_page(
    page: fitz.Page,
    page_info: PageInfo,
    blocks: list[TextBlockRecord],
) -> None:
    if not blocks:
        return

    protected = page_info.protected_mockup_zones
    residual_targets: list[tuple[fitz.Rect, float, bool]] = []
    has_redactions = False

    for block in blocks:
        if not block.flow_bands and _is_protected(block.bbox_pt, protected):
            continue

        clean_rects = _resolve_vector_clean_rects(block)
        cleaned_any_subrect = False
        for sub_bbox in clean_rects:
            if _is_protected(sub_bbox, protected):
                continue

            padded_bbox = fitz.Rect(
                sub_bbox.x - 0.5,
                sub_bbox.y - 0.5,
                sub_bbox.x1 + 0.5,
                sub_bbox.y1 + 0.5,
            )
            safe_rect = _clip_rect_away_from_protected(padded_bbox, page.rect, protected)
            if safe_rect is None:
                continue

            had_pdf_text = bool(page.get_text("text", clip=safe_rect).strip())
            page.add_redact_annot(safe_rect, fill=False)
            has_redactions = True
            cleaned_any_subrect = True

            # If text was baked into a raster/hybrid layer (no PDF text spans), queue seamless patch clean
            if not had_pdf_text or page_info.page_kind.upper() == "HYBRID":
                exact_rect = _clip_rect_away_from_protected(
                    fitz.Rect(sub_bbox.to_rect_tuple()),
                    page.rect,
                    protected,
                )
                if exact_rect is not None and not had_pdf_text:
                    residual_targets.append((exact_rect, block.font_size_pt, False))

        if not cleaned_any_subrect:
            continue

        # Always erase old inline icon positions (padded by 2.2pt for vector strokes) so they never ghost behind reflowed Vietnamese text
        for icon in block.inline_icons:
            if _is_protected(icon.orig_bbox_pt, protected):
                continue
            padded_icon_box = fitz.Rect(
                icon.orig_bbox_pt.x - 2.2,
                icon.orig_bbox_pt.y - 2.2,
                icon.orig_bbox_pt.x1 + 2.2,
                icon.orig_bbox_pt.y1 + 2.2,
            )
            icon_rect = _clip_rect_away_from_protected(
                padded_icon_box,
                page.rect,
                protected,
            )
            if icon_rect is not None:
                residual_targets.append((icon_rect, block.font_size_pt, True))

    if has_redactions:
        page.apply_redactions(
            images=fitz.PDF_REDACT_IMAGE_NONE,
            graphics=fitz.PDF_REDACT_LINE_ART_NONE,
            text=fitz.PDF_REDACT_TEXT_REMOVE,
        )

    # Guard pixel inpainting against touching neighboring non-icon raster illustrations too
    icon_boxes = [ic.orig_bbox_pt for b in blocks for ic in b.inline_icons]
    extra_art_guards: list[BBoxPt] = []
    for obs in page_info.graphic_obstacles:
        if obs.area() < 600.0:
            continue
        # Only skip small obstacles that actually represent an extracted inline icon itself;
        # NEVER drop large raster card artwork or illustrations!
        is_same_as_icon = False
        if obs.area() <= 900.0:
            for icb in icon_boxes:
                ix0 = max(obs.x, icb.x)
                iy0 = max(obs.y, icb.y)
                ix1 = min(obs.x1, icb.x1)
                iy1 = min(obs.y1, icb.y1)
                if ix1 > ix0 and iy1 > iy0 and ((ix1 - ix0) * (iy1 - iy0)) >= 0.45 * obs.area():
                    is_same_as_icon = True
                    break
        if not is_same_as_icon:
            extra_art_guards.append(obs)
    inpaint_guards = list(protected) + extra_art_guards

    for target_rect, font_size_pt, is_icon in residual_targets:
        _clean_residual_patch_on_vector_page(
            page=page,
            target_rect=target_rect,
            protected_zones=inpaint_guards,
            font_size_pt=font_size_pt,
            is_icon=is_icon,
        )


def _clean_scan_page_to_doc(
    src_page: fitz.Page,
    out_doc: fitz.Document,
    page_info: PageInfo,
    blocks: list[TextBlockRecord],
) -> None:
    pix = src_page.get_pixmap(dpi=CLEAN_DPI, alpha=False)
    page_rgb = _pixmap_to_rgb(pix)
    h, w = page_rgb.shape[:2]
    sx = w / src_page.rect.width
    sy = h / src_page.rect.height
    protected = page_info.protected_mockup_zones

    regions: list[tuple[BBoxPt, float, bool]] = []
    for block in blocks:
        if block.flow_bands:
            added_band = False
            for band in block.flow_bands:
                if not _is_protected(band, protected):
                    regions.append((band, block.font_size_pt, False))
                    added_band = True
            if not added_band:
                continue
        else:
            if _is_protected(block.bbox_pt, protected):
                continue
            regions.append((block.bbox_pt, block.font_size_pt, False))
        for icon in block.inline_icons:
            if not _is_protected(icon.orig_bbox_pt, protected):
                regions.append((icon.orig_bbox_pt, block.font_size_pt, True))

    for bbox, fs_pt, is_icon in regions:
        pad_px = 14
        ix0 = max(0, int(round((bbox.x - src_page.rect.x0 - 1.0) * sx)))
        iy0 = max(0, int(round((bbox.y - src_page.rect.y0 - 1.0) * sy)))
        ix1 = min(w, int(round((bbox.x1 - src_page.rect.x0 + 1.0) * sx)))
        iy1 = min(h, int(round((bbox.y1 - src_page.rect.y0 + 1.0) * sy)))
        if ix1 <= ix0 or iy1 <= iy0:
            continue

        cx0 = max(0, ix0 - pad_px)
        cy0 = max(0, iy0 - pad_px)
        cx1 = min(w, ix1 + pad_px)
        cy1 = min(h, iy1 + pad_px)

        crop_rgb = page_rgb[cy0:cy1, cx0:cx1]
        ch, cw = crop_rgb.shape[:2]
        rx0, ry0 = ix0 - cx0, iy0 - cy0
        rx1, ry1 = ix1 - cx0, iy1 - cy0

        ring_bool = np.ones((ch, cw), dtype=bool)
        ring_bool[ry0:ry1, rx0:rx1] = False
        border_px = crop_rgb[ring_bool]
        ring_median = (
            np.median(border_px, axis=0).astype(np.float32)
            if border_px.size > 0
            else np.array([255.0, 255.0, 255.0], dtype=np.float32)
        )

        local_mask = np.zeros((ch, cw), dtype=np.uint8)
        local_mask[ry0:ry1, rx0:rx1] = _build_stroke_mask(
            crop_rgb[ry0:ry1, rx0:rx1],
            ring_median,
            font_size_pt=fs_pt,
            is_icon=is_icon,
        )
        _zero_protected_in_mask(
            local_mask,
            src_page.rect.x0 + (cx0 / sx),
            src_page.rect.y0 + (cy0 / sy),
            sx,
            sy,
            protected,
        )

        if int(np.count_nonzero(local_mask)) == 0:
            continue

        crop_bgr = cv2.cvtColor(crop_rgb, cv2.COLOR_RGB2BGR)
        inpainted_bgr = cv2.inpaint(crop_bgr, local_mask, inpaintRadius=3, flags=cv2.INPAINT_TELEA)
        page_rgb[cy0:cy1, cx0:cx1] = cv2.cvtColor(inpainted_bgr, cv2.COLOR_BGR2RGB)

    buf = io.BytesIO()
    Image.fromarray(page_rgb).save(buf, format="JPEG", quality=92, optimize=True)

    target_w = page_info.width_pt if page_info.width_pt > 0 else float(src_page.rect.width)
    target_h = page_info.height_pt if page_info.height_pt > 0 else float(src_page.rect.height)
    new_page = out_doc.new_page(width=target_w, height=target_h)
    new_page.insert_image(new_page.rect, stream=buf.getvalue())


def _clean_single_page_to_pdf_bytes(
    input_pdf_str: str,
    pno: int,
    pinfo: PageInfo,
    page_blocks: list[TextBlockRecord],
) -> tuple[int, bytes]:
    """Thread-safe worker: opens its own fitz.Document handle, cleans 1 page, returns serialized 1-page PDF bytes."""
    with ExitStack() as stack:
        src_doc = stack.enter_context(fitz.open(input_pdf_str))
        tmp_doc = stack.enter_context(fitz.open())
        if src_doc.is_encrypted or src_doc.needs_pass:
            src_doc.authenticate("")
        src_idx = pno - 1
        if pinfo.page_kind.upper() == "SCAN":
            _clean_scan_page_to_doc(
                src_page=src_doc[src_idx],
                out_doc=tmp_doc,
                page_info=pinfo,
                blocks=page_blocks,
            )
        else:
            tmp_doc.insert_pdf(src_doc, from_page=src_idx, to_page=src_idx)
            _clean_vector_or_hybrid_page(
                page=tmp_doc[-1],
                page_info=pinfo,
                blocks=page_blocks,
            )
        return pno, tmp_doc.tobytes(deflate=True)


def clean_pdf_pages(
    input_pdf: Path,
    ws_dir: Path,
    page_numbers: list[int] | None = None,
) -> Path:
    """Surgically clean extracted text & old inline icons while preserving vector art & mockup zones."""
    input_pdf = Path(input_pdf)
    ws_dir = Path(ws_dir)
    ws_dir.mkdir(parents=True, exist_ok=True)

    src_doc = fitz.open(input_pdf)
    try:
        if src_doc.is_encrypted or src_doc.needs_pass:
            src_doc.authenticate("")
            if src_doc.needs_pass:
                raise PermissionError(
                    f"PDF '{input_pdf.name}' requires a user password and cannot be unlocked automatically."
                )

        pages_map = _load_page_analysis(ws_dir, src_doc)
        blocks_by_page = _load_blocks_by_page(ws_dir)

        total_pages = len(src_doc)
        if page_numbers is None:
            selected_pnos = list(range(1, total_pages + 1))
        else:
            selected_pnos = [p for p in page_numbers if 1 <= p <= total_pages]

        out_doc = fitz.open()
        try:
            if len(selected_pnos) >= 4:
                # Thread-safe parallel cleaning: each worker owns its own fitz.Document handle
                max_workers = min(4, max(2, os.cpu_count() or 2), len(selected_pnos))
                input_str = str(input_pdf)
                page_bytes_by_pno: dict[int, bytes] = {}
                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    futures = [
                        pool.submit(
                            _clean_single_page_to_pdf_bytes,
                            input_str,
                            pno,
                            pages_map[pno],
                            blocks_by_page.get(pno, []),
                        )
                        for pno in selected_pnos
                    ]
                    for fut in futures:
                        res_pno, pdf_bytes = fut.result()
                        page_bytes_by_pno[res_pno] = pdf_bytes

                for pno in selected_pnos:
                    part_doc = fitz.open(stream=page_bytes_by_pno[pno], filetype="pdf")
                    try:
                        out_doc.insert_pdf(part_doc)
                    finally:
                        part_doc.close()
            else:
                for pno in selected_pnos:
                    src_idx = pno - 1
                    pinfo = pages_map[pno]
                    page_blocks = blocks_by_page.get(pno, [])

                    if pinfo.page_kind.upper() == "SCAN":
                        _clean_scan_page_to_doc(
                            src_page=src_doc[src_idx],
                            out_doc=out_doc,
                            page_info=pinfo,
                            blocks=page_blocks,
                        )
                    else:
                        out_doc.insert_pdf(src_doc, from_page=src_idx, to_page=src_idx)
                        dest_page = out_doc[-1]
                        _clean_vector_or_hybrid_page(
                            page=dest_page,
                            page_info=pinfo,
                            blocks=page_blocks,
                        )

            cleaned_path = ws_dir / "cleaned_base.pdf"
            out_doc.save(cleaned_path, garbage=3, deflate=True)

            index_path = ws_dir / "cleaned_pages_index.json"
            index_path.write_text(
                json.dumps({"page_numbers": selected_pnos}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            return cleaned_path
        finally:
            out_doc.close()
    finally:
        src_doc.close()
