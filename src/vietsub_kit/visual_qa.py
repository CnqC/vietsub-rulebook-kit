from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
import math
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pymupdf as fitz
from PIL import Image, ImageDraw

from vietsub_kit.models import BBoxPt, JobState, PageInfo, TextBlockRecord
from vietsub_kit.workspace import save_job_state

# Matches genuine TOC / Index dot leaders (>=4 dots, or >=3 dots followed by a page number),
# while ignoring normal prose ellipses like "many doors..."
TOC_DOT_RUN_RE = re.compile(r"(?:\.\s*){4,}|(?:\.\s*){3,}\s*\d+")
TOC_TRAILING_PAGE_RE = re.compile(r"\d+(?:\s*[,–\-]\s*\d+)*\s*$")
ICON_TOKEN_RE = re.compile(r"\[ICON_[A-Za-z0-9_.-]+\]")


def compute_qa_cache_fingerprint(ws_dir: Path, page_numbers: list[int]) -> str:
    """Compute a fast deterministic cache fingerprint for render -> verify-layout skip-if-fresh."""
    ws_dir = Path(ws_dir)
    h = hashlib.sha256()
    h.update(json.dumps(sorted(set(int(p) for p in page_numbers))).encode("utf-8"))
    for fname in ("localized_draft.pdf", "cleaned_base.pdf"):
        fpath = ws_dir / fname
        if fpath.exists():
            st = fpath.stat()
            h.update(f"|{fname}:{st.st_size}:{st.st_mtime_ns}".encode("utf-8"))
        else:
            h.update(f"|{fname}:missing".encode("utf-8"))
    for fname in (
        "01_Page_Analysis.json",
        "cleaned_pages_index.json",
        "layout_boxes.json",
        "translations_map.json",
        "layout_overrides.json",
    ):
        fpath = ws_dir / fname
        if fpath.exists():
            data = fpath.read_bytes()
            h.update(f"|{fname}:{len(data)}:".encode("utf-8"))
            h.update(hashlib.sha256(data).digest())
        else:
            h.update(f"|{fname}:missing".encode("utf-8"))
    return h.hexdigest()


def has_vietnamese_diacritic(text: str) -> bool:
    """Return True if text contains any non-ASCII alphabetic character (Vietnamese diacritics)."""
    plain = ICON_TOKEN_RE.sub("", text or "")
    return any(ord(ch) > 127 and ch.isalpha() for ch in plain)


def _bbox_from_any(val: BBoxPt | dict[str, Any]) -> BBoxPt:
    if isinstance(val, BBoxPt):
        return val
    return BBoxPt.from_dict(val)


def _intersect_bbox(a: BBoxPt, b: BBoxPt) -> BBoxPt | None:
    ix0 = max(a.x, b.x)
    iy0 = max(a.y, b.y)
    ix1 = min(a.x1, b.x1)
    iy1 = min(a.y1, b.y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return None
    return BBoxPt(x=ix0, y=iy0, width=ix1 - ix0, height=iy1 - iy0)


def _intersection_area(a: BBoxPt, b: BBoxPt) -> float:
    inter = _intersect_bbox(a, b)
    return inter.area() if inter is not None else 0.0


def _union_bboxes(rects: list[BBoxPt]) -> BBoxPt:
    if not rects:
        return BBoxPt(0.0, 0.0, 0.0, 0.0)
    x0 = min(r.x for r in rects)
    y0 = min(r.y for r in rects)
    x1 = max(r.x1 for r in rects)
    y1 = max(r.y1 for r in rects)
    return BBoxPt(x=x0, y=y0, width=max(0.0, x1 - x0), height=max(0.0, y1 - y0))


def is_bbox_protected(bbox: BBoxPt, protected_zones: list[BBoxPt]) -> bool:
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
            inter_area = _intersection_area(bbox, pz)
            if inter_area >= 0.45 * bbox.area():
                return True
    return False


def save_flagged_comparison_webp(
    ref_page: fitz.Page,
    loc_page: fitz.Page,
    out_webp: Path,
    flagged_rects: list[BBoxPt],
) -> None:
    out_webp.parent.mkdir(parents=True, exist_ok=True)
    dpi = 120
    pix_left = ref_page.get_pixmap(dpi=dpi, alpha=False)
    pix_right = loc_page.get_pixmap(dpi=dpi, alpha=False)

    img_left = Image.frombytes("RGB", (pix_left.width, pix_left.height), pix_left.samples)
    img_right = Image.frombytes("RGB", (pix_right.width, pix_right.height), pix_right.samples)

    sx = pix_right.width / max(1.0, float(loc_page.rect.width))
    sy = pix_right.height / max(1.0, float(loc_page.rect.height))
    draw = ImageDraw.Draw(img_right)
    for bbox in flagged_rects:
        if bbox.area() <= 0.0:
            continue
        x0 = (bbox.x - float(loc_page.rect.x0)) * sx
        y0 = (bbox.y - float(loc_page.rect.y0)) * sy
        x1 = (bbox.x1 - float(loc_page.rect.x0)) * sx
        y1 = (bbox.y1 - float(loc_page.rect.y0)) * sy
        draw.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], outline=(225, 45, 45), width=2)

    gap = 12
    canvas_w = img_left.width + gap + img_right.width
    canvas_h = max(img_left.height, img_right.height)
    canvas = Image.new("RGB", (canvas_w, canvas_h), (36, 38, 42))
    canvas.paste(img_left, (0, 0))
    canvas.paste(img_right, (img_left.width + gap, 0))
    canvas.save(out_webp, format="WEBP", quality=80)


def _extract_page_text_line_rects(page: fitz.Page) -> list[tuple[BBoxPt, str]]:
    """Extract trimmed non-whitespace text lines and their exact tight bboxes from a PDF page."""
    lines_out: list[tuple[BBoxPt, str]] = []
    try:
        td = page.get_text(
            "dict",
            flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES,
        )
    except Exception:
        return lines_out

    for tb in td.get("blocks", []):
        if tb.get("type", 0) != 0:
            continue
        for ln in tb.get("lines", []):
            non_empty_rects: list[BBoxPt] = []
            parts: list[str] = []
            for sp in ln.get("spans", []):
                txt = str(sp.get("text", ""))
                if not txt.strip():
                    if parts and txt:
                        parts.append(txt)
                    continue
                sb = sp.get("bbox")
                if sb and len(sb) == 4:
                    w = float(sb[2]) - float(sb[0])
                    h = float(sb[3]) - float(sb[1])
                    if w > 0.2 and h > 0.2:
                        non_empty_rects.append(BBoxPt(x=float(sb[0]), y=float(sb[1]), width=w, height=h))
                parts.append(txt)
            joined = "".join(parts).strip()
            if joined and non_empty_rects:
                lines_out.append((_union_bboxes(non_empty_rects), joined))
    return lines_out


def _deduplicate_bboxes(rects: list[BBoxPt], tol: float = 2.5) -> list[BBoxPt]:
    unique: list[BBoxPt] = []
    for r in rects:
        if r.width < 1.0 or r.height < 1.0:
            continue
        dup = False
        for u in unique:
            if (
                abs(r.x - u.x) <= tol
                and abs(r.y - u.y) <= tol
                and abs(r.x1 - u.x1) <= tol
                and abs(r.y1 - u.y1) <= tol
            ):
                dup = True
                break
        if not dup:
            unique.append(r)
    return unique


def _collect_geometric_obstacles(
    orig_page: fitz.Page,
    page_info: PageInfo,
    active_blocks: list[TextBlockRecord],
) -> list[BBoxPt]:
    """Collect non-background raster images (xref > 0) and page_info.graphic_obstacles,
    excluding extracted inline icon footprints."""
    page_area = max(1.0, float(orig_page.rect.width) * float(orig_page.rect.height))
    candidates: list[BBoxPt] = list(page_info.graphic_obstacles)

    try:
        for info in orig_page.get_image_info(xrefs=True):
            xref = int(info.get("xref", 0) or 0)
            if xref <= 0:
                continue
            bb = info.get("bbox")
            if not bb or len(bb) != 4:
                continue
            w = float(bb[2]) - float(bb[0])
            h = float(bb[3]) - float(bb[1])
            area = w * h
            # Exclude tiny noise, scanline slivers (<6pt), and full/half-page backgrounds
            if w < 6.0 or h < 6.0:
                continue
            if 64.0 <= area < 0.42 * page_area:
                candidates.append(BBoxPt(x=float(bb[0]), y=float(bb[1]), width=w, height=h))
    except Exception:
        pass

    inline_icon_rects = [ic.orig_bbox_pt for blk in active_blocks for ic in blk.inline_icons]
    filtered: list[BBoxPt] = []
    for obs in _deduplicate_bboxes(candidates):
        if any(
            _intersection_area(obs, icr) >= 0.55 * min(max(1.0, obs.area()), max(1.0, icr.area()))
            for icr in inline_icon_rects
        ):
            continue
        filtered.append(obs)
    return filtered


def _render_page_rgb(page: fitz.Page, dpi: int = 100) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    if pix.width <= 0 or pix.height <= 0:
        return np.zeros((1, 1, 3), dtype=np.uint8)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()


def _bbox_to_px_slice(
    bbox: BBoxPt,
    page_rect: fitz.Rect,
    img_w: int,
    img_h: int,
) -> tuple[int, int, int, int]:
    sx = img_w / max(1.0, float(page_rect.width))
    sy = img_h / max(1.0, float(page_rect.height))
    x0 = int(math.floor((bbox.x - float(page_rect.x0)) * sx))
    y0 = int(math.floor((bbox.y - float(page_rect.y0)) * sy))
    x1 = int(math.ceil((bbox.x1 - float(page_rect.x0)) * sx))
    y1 = int(math.ceil((bbox.y1 - float(page_rect.y0)) * sy))
    x0 = max(0, min(img_w, x0))
    y0 = max(0, min(img_h, y0))
    x1 = max(x0, min(img_w, x1))
    y1 = max(y0, min(img_h, y1))
    return x0, y0, x1, y1


def _resolve_block_rendered_lines(
    rep: dict[str, Any],
    loc_lines: list[tuple[BBoxPt, str]],
) -> list[BBoxPt]:
    raw_lines = rep.get("rendered_line_rects")
    if isinstance(raw_lines, list) and raw_lines:
        return [_bbox_from_any(r) for r in raw_lines]

    rb = _bbox_from_any(rep["rendered_bbox"])
    matched: list[BBoxPt] = []
    padded = BBoxPt(rb.x - 2.0, rb.y - 2.0, rb.width + 4.0, rb.height + 4.0)
    for lr, _txt in loc_lines:
        if lr.area() <= 0.0:
            continue
        cx = lr.x + lr.width * 0.5
        cy = lr.y + lr.height * 0.5
        if (padded.x <= cx <= padded.x1 and padded.y <= cy <= padded.y1) or (
            _intersection_area(lr, padded) >= 0.55 * lr.area()
        ):
            matched.append(lr)
    return matched if matched else [rb]


def _resolve_block_orig_lines(
    blk: TextBlockRecord,
    orig_lines: list[tuple[BBoxPt, str]],
) -> list[BBoxPt]:
    if blk.orig_line_rects:
        return list(blk.orig_line_rects)
    sb = blk.bbox_pt
    padded = BBoxPt(sb.x - 2.0, sb.y - 2.0, sb.width + 4.0, sb.height + 4.0)
    matched: list[BBoxPt] = []
    for lr, _txt in orig_lines:
        if lr.area() <= 0.0:
            continue
        if _intersection_area(lr, padded) >= 0.45 * lr.area():
            matched.append(lr)
    return matched


def _make_issue(
    code: str,
    severity: str,
    page_number: int,
    block_id: str,
    bbox: BBoxPt,
    message: str,
    related_block_id: str = "",
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "page_number": page_number,
        "block_id": block_id,
        "related_block_id": related_block_id,
        "bbox": bbox.to_dict(),
        "message": message,
        "metrics": metrics or {},
    }


def audit_page_visual_layout(
    orig_page: fitz.Page,
    cleaned_page: fitz.Page,
    loc_page: fitz.Page,
    page_info: PageInfo,
    active_blocks: list[TextBlockRecord],
    block_reports: list[dict[str, Any]],
) -> dict[str, Any]:
    """Run 5 zero-token visual & geometric layout quality checks on a single rendered page."""
    pno = int(page_info.page_number)
    issues: list[dict[str, Any]] = []
    offending_rects: list[BBoxPt] = []

    blk_by_id = {b.block_id: b for b in active_blocks}
    orig_lines = _extract_page_text_line_rects(orig_page)
    loc_lines = _extract_page_text_line_rects(loc_page)
    geo_obstacles = _collect_geometric_obstacles(orig_page, page_info, active_blocks)

    # Pre-resolve normalized per-block context
    entries: list[dict[str, Any]] = []
    for rep in block_reports:
        bid = str(rep["block_id"])
        blk = blk_by_id.get(bid)
        if blk is None:
            continue
        rb = _bbox_from_any(rep["rendered_bbox"])
        sb = _bbox_from_any(rep["source_bbox"]) if "source_bbox" in rep else blk.bbox_pt
        r_lines = _resolve_block_rendered_lines(rep, loc_lines)
        o_lines = _resolve_block_orig_lines(blk, orig_lines)
        raw_rep_txt = rep.get("target_text")
        t_text = str(raw_rep_txt if raw_rep_txt is not None else blk.source_text)
        if t_text.replace("\u200b", "").strip() == "":
            continue
        entries.append(
            {
                "block": blk,
                "report": rep,
                "block_id": bid,
                "rendered_bbox": rb,
                "source_bbox": sb,
                "rendered_lines": r_lines,
                "orig_lines": o_lines,
                "target_text": t_text,
                "line_count": int(rep.get("line_count", len(r_lines))),
                "font_size_pt": float(rep.get("font_size_pt", blk.font_size_pt)),
            }
        )

    # ------------------------------------------------------------------
    # 1. TEXT_ON_GRAPHIC_COLLISION (Layer A: Geometric + Layer B: Clutter)
    # ------------------------------------------------------------------
    geo_flagged_rects_by_block: dict[str, list[BBoxPt]] = {}

    for ent in entries:
        blk: TextBlockRecord = ent["block"]
        bid: str = ent["block_id"]
        o_lines: list[BBoxPt] = ent["orig_lines"]
        orig_total_area = sum(r.area() for r in o_lines) if o_lines else max(1.0, blk.bbox_pt.area())

        for obs_idx, obs in enumerate(geo_obstacles):
            # If original text of this block was intentionally placed on top of this graphic (banner/panel),
            # treat obs as a backdrop rather than a forbidden obstacle.
            if o_lines:
                orig_on_obs = sum(_intersection_area(r, obs) for r in o_lines)
            else:
                orig_on_obs = _intersection_area(blk.bbox_pt, obs)
            if orig_total_area > 0.0 and (orig_on_obs / orig_total_area) >= 0.45:
                continue

            colliding_inters: list[BBoxPt] = []
            max_inter_area = 0.0
            max_line_ratio = 0.0

            for lr in ent["rendered_lines"]:
                inter = _intersect_bbox(lr, obs)
                if inter is None or inter.width < 3.0 or inter.height < 3.0:
                    continue
                inter_area = inter.area()
                line_ratio = inter_area / max(1.0, lr.area())
                if not (inter_area > 18.0 or line_ratio > 0.12):
                    continue

                # Check whether ANY original text on orig_page overlapped this intersection area
                orig_ov = sum(_intersection_area(inter, olr) for olr, _ in orig_lines)
                if orig_ov < inter_area * 0.35:
                    colliding_inters.append(inter)
                    max_inter_area = max(max_inter_area, inter_area)
                    max_line_ratio = max(max_line_ratio, line_ratio)

            if colliding_inters:
                union_inter = _union_bboxes(colliding_inters)
                geo_flagged_rects_by_block.setdefault(bid, []).append(union_inter)
                issues.append(
                    _make_issue(
                        code="TEXT_ON_GRAPHIC_COLLISION",
                        severity="ERROR",
                        page_number=pno,
                        block_id=bid,
                        bbox=union_inter,
                        message=(
                            f"Khối {bid} có chữ dịch đè lên hình ảnh/biểu tượng gốc "
                            f"(diện tích giao {max_inter_area:.1f} pt², tỷ lệ dòng {max_line_ratio * 100:.0f}%)."
                        ),
                        metrics={
                            "layer": "geometric",
                            "obstacle_index": obs_idx,
                            "inter_area_pt2": round(max_inter_area, 2),
                            "line_overlap_ratio": round(max_line_ratio, 3),
                        },
                    )
                )
                offending_rects.append(union_inter)

    # Layer B: Pixel Background Clutter on cleaned_page at 100 DPI
    clean_rgb = _render_page_rgb(cleaned_page, dpi=100)
    ch, cw = clean_rgb.shape[:2]
    clean_gray = cv2.cvtColor(clean_rgb, cv2.COLOR_RGB2GRAY)
    clean_edges = cv2.Canny(clean_gray, 60, 150)
    edge_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    edge_zone = cv2.dilate(clean_edges, edge_kernel, iterations=1) > 0

    for ent in entries:
        blk = ent["block"]
        bid = ent["block_id"]
        o_lines = ent["orig_lines"]
        if not o_lines or abs(blk.rotation_deg) > 1.0:
            continue

        # Sample clean background under original text lines (and fill intra-band vertical gaps)
        orig_mask = np.zeros((ch, cw), dtype=bool)
        per_line_refs: list[tuple[float, np.ndarray]] = []
        ref_pixel_chunks: list[np.ndarray] = []
        ref_edge_chunks: list[np.ndarray] = []
        sorted_orig = sorted(o_lines, key=lambda r: (r.y, r.x))
        for idx_o, olr in enumerate(sorted_orig):
            ox0, oy0, ox1, oy1 = _bbox_to_px_slice(olr, cleaned_page.rect, cw, ch)
            if ox1 - ox0 < 2 or oy1 - oy0 < 2:
                continue
            # Dilate footprint by 2px so slight baseline shifts don't look like new encroachment
            orig_mask[max(0, oy0 - 2) : min(ch, oy1 + 2), max(0, ox0 - 2) : min(cw, ox1 + 2)] = True
            line_px = clean_rgb[oy0:oy1, ox0:ox1].reshape(-1, 3)
            ref_pixel_chunks.append(line_px)
            ref_edge_chunks.append(clean_edges[oy0:oy1, ox0:ox1].reshape(-1))
            per_line_refs.append((olr.y + olr.height * 0.5, line_px))

            # Fill intra-paragraph vertical inter-line gap between consecutive aligned lines
            if idx_o > 0:
                prev_r = sorted_orig[idx_o - 1]
                vgap = olr.y - prev_r.y1
                if 0.0 <= vgap <= max(prev_r.height, olr.height) * 0.9:
                    gap_x0 = max(prev_r.x, olr.x)
                    gap_x1 = min(prev_r.x1, olr.x1)
                    if gap_x1 - gap_x0 >= 12.0:
                        gx0, gy0, gx1, gy1 = _bbox_to_px_slice(
                            BBoxPt(gap_x0, prev_r.y1, gap_x1 - gap_x0, vgap + 1.0),
                            cleaned_page.rect,
                            cw,
                            ch,
                        )
                        orig_mask[gy0:gy1, gx0:gx1] = True

        if not ref_pixel_chunks:
            continue
        ref_pixels = np.concatenate(ref_pixel_chunks, axis=0)
        if ref_pixels.shape[0] < 12:
            continue
        global_ref_median_rgb = np.median(ref_pixels, axis=0).astype(np.float32)
        ref_std = float(np.mean(np.std(ref_pixels.astype(np.float32), axis=0)))
        # If the original text itself was already placed on heavily detailed/multicolor artwork, skip clutter check
        if ref_std > 42.0:
            continue
        ref_edge_ratio = float(np.mean(np.concatenate(ref_edge_chunks, axis=0) > 0))

        prior_geo_rects = geo_flagged_rects_by_block.get(bid, [])
        clutter_rects: list[BBoxPt] = []
        worst_clutter = 0.0
        worst_new_ratio = 0.0

        for lr in ent["rendered_lines"]:
            # Skip if geometric check already flagged this exact line collision
            if any(_intersection_area(lr, gr) >= 12.0 for gr in prior_geo_rects):
                continue
            # Inset line rect slightly vertically so font ascender/descender bbox padding doesn't graze adjacent borders
            v_inset = min(1.5, lr.height * 0.15)
            sample_lr = BBoxPt(lr.x, lr.y + v_inset, lr.width, max(2.0, lr.height - 2.0 * v_inset))
            px0, py0, px1, py1 = _bbox_to_px_slice(sample_lr, cleaned_page.rect, cw, ch)
            if (px1 - px0) < 6 or (py1 - py0) < 4:
                continue
            new_mask = ~orig_mask[py0:py1, px0:px1]
            new_count = int(np.sum(new_mask))
            total_count = new_mask.size
            if total_count <= 0 or new_count < 18:
                continue
            new_area_ratio = new_count / float(total_count)

            # Use local vertical background reference (handles smooth sky/sand gradients on tall blocks)
            lr_mid_y = lr.y + lr.height * 0.5
            local_chunks = [px for ly, px in per_line_refs if abs(ly - lr_mid_y) <= 35.0]
            if local_chunks:
                local_ref = np.concatenate(local_chunks, axis=0)
                ref_median_rgb = np.median(local_ref, axis=0).astype(np.float32) if local_ref.shape[0] >= 12 else global_ref_median_rgb
            else:
                ref_median_rgb = global_ref_median_rgb

            roi_rgb = clean_rgb[py0:py1, px0:px1].astype(np.float32)
            roi_edges = clean_edges[py0:py1, px0:px1]
            roi_ez = edge_zone[py0:py1, px0:px1]

            patch_rgb = roi_rgb[new_mask]
            patch_edges = roi_edges[new_mask]
            patch_edge_zone = roi_ez[new_mask]

            rgb_dist = np.linalg.norm(patch_rgb - ref_median_rgb, axis=1)
            vivid_diff = rgb_dist > 48.0
            vivid_count = int(np.sum(vivid_diff))
            vivid_ratio = float(np.mean(vivid_diff))
            edge_clutter_ratio = float(np.mean(vivid_diff & patch_edge_zone))
            new_edge_ratio = float(np.mean(patch_edges > 0))

            # Full-line clutter check (when >= 20% of the line sits over new area)
            line_hit = (
                new_area_ratio > 0.20
                and vivid_count >= 20
                and vivid_ratio > 0.14
                and (
                    edge_clutter_ratio > 0.08
                    or (new_edge_ratio > 0.06 and new_edge_ratio > max(0.05, ref_edge_ratio * 1.8))
                )
            )

            # Local sliding-window check (~18pt wide) to catch a single trailing/leading word colliding with a thin arrow or badge!
            local_hit = False
            local_clutter = 0.0
            if not line_hit and vivid_count >= 14:
                sx_px = cw / max(1.0, float(cleaned_page.rect.width))
                win_w = max(8, int(round(18.0 * sx_px)))
                roi_w = px1 - px0
                step_w = max(4, win_w // 2)
                starts = list(range(0, max(1, roi_w - win_w + 1), step_w))
                if roi_w > win_w and (starts[-1] + win_w) < roi_w:
                    starts.append(roi_w - win_w)
                for wx0 in starts:
                    wx1 = min(roi_w, wx0 + win_w)
                    w_mask = new_mask[:, wx0:wx1]
                    w_new_cnt = int(np.sum(w_mask))
                    if w_new_cnt < 18:
                        continue
                    w_rgb = roi_rgb[:, wx0:wx1][w_mask]
                    w_ez = roi_ez[:, wx0:wx1][w_mask]
                    w_ed = roi_edges[:, wx0:wx1][w_mask]
                    w_dist = np.linalg.norm(w_rgb - ref_median_rgb, axis=1)
                    w_vivid = w_dist > 48.0
                    w_v_cnt = int(np.sum(w_vivid))
                    w_v_ratio = float(np.mean(w_vivid))
                    w_ez_ratio = float(np.mean(w_vivid & w_ez))
                    w_ed_ratio = float(np.mean(w_ed > 0))
                    if w_v_cnt >= 14 and w_v_ratio >= 0.28 and (
                        w_ez_ratio >= 0.12
                        or (w_ed_ratio >= 0.10 and w_ed_ratio > max(0.07, ref_edge_ratio * 2.2))
                    ):
                        local_hit = True
                        local_clutter = max(local_clutter, max(w_v_ratio, w_ez_ratio))
                        break

            if line_hit or local_hit:
                clutter_rects.append(lr)
                worst_clutter = max(worst_clutter, local_clutter if local_hit else max(vivid_ratio, edge_clutter_ratio))
                worst_new_ratio = max(worst_new_ratio, new_area_ratio)

        if clutter_rects:
            union_clutter = _union_bboxes(clutter_rects)
            issues.append(
                _make_issue(
                    code="TEXT_ON_GRAPHIC_COLLISION",
                    severity="ERROR",
                    page_number=pno,
                    block_id=bid,
                    bbox=union_clutter,
                    message=(
                        f"Khối {bid} tràn ra ngoài vùng nền sạch và đè lên chi tiết đồ họa/mũi tên trên nền trang "
                        f"(tỷ lệ nhiễu nền {worst_clutter * 100:.0f}%)."
                    ),
                    metrics={
                        "layer": "pixel_clutter",
                        "clutter_ratio": round(worst_clutter, 3),
                        "new_area_ratio": round(worst_new_ratio, 3),
                        "ref_bg_std": round(ref_std, 2),
                    },
                )
            )
            offending_rects.append(union_clutter)

    # ------------------------------------------------------------------
    # 2. TOC_STRUCTURE_BROKEN
    # ------------------------------------------------------------------
    orig_toc_lines = [(lr, txt) for lr, txt in orig_lines if TOC_DOT_RUN_RE.search(txt)]
    orig_toc_count = len(orig_toc_lines)

    good_toc_entries: list[dict[str, Any]] = []
    for ent in entries:
        blk = ent["block"]
        bid = ent["block_id"]
        t_text = ent["target_text"]
        rb = ent["rendered_bbox"]
        dot_runs = TOC_DOT_RUN_RE.findall(t_text)
        is_toc = (blk.toc_structure is not None) or (len(dot_runs) >= 1)

        if len(dot_runs) >= 2:
            issues.append(
                _make_issue(
                    code="TOC_STRUCTURE_BROKEN",
                    severity="ERROR",
                    page_number=pno,
                    block_id=bid,
                    bbox=rb,
                    message=(
                        f"Khối {bid} gộp chung {len(dot_runs)} dòng mục lục vào cùng 1 đoạn văn làm vỡ bảng mục lục."
                    ),
                    metrics={"dot_run_count": len(dot_runs)},
                )
            )
            offending_rects.append(rb)
            continue

        if is_toc:
            if ent["line_count"] > 1:
                issues.append(
                    _make_issue(
                        code="TOC_STRUCTURE_BROKEN",
                        severity="ERROR",
                        page_number=pno,
                        block_id=bid,
                        bbox=rb,
                        message=(
                            f"Dòng mục lục {bid} bị rớt xuống {ent['line_count']} dòng làm vỡ bố cục mục lục."
                        ),
                        metrics={"line_count": ent["line_count"]},
                    )
                )
                offending_rects.append(rb)
            else:
                good_toc_entries.append(ent)

    if orig_toc_count >= 3:
        if len(good_toc_entries) < orig_toc_count * 0.7:
            toc_region = _union_bboxes([lr for lr, _ in orig_toc_lines])
            issues.append(
                _make_issue(
                    code="TOC_STRUCTURE_BROKEN",
                    severity="ERROR",
                    page_number=pno,
                    block_id="",
                    bbox=toc_region,
                    message=(
                        f"Trang có {orig_toc_count} dòng mục lục gốc nhưng chỉ render được "
                        f"{len(good_toc_entries)} dòng đơn hợp lệ — cấu trúc mục lục bị gộp/mất dòng."
                    ),
                    metrics={
                        "orig_toc_count": orig_toc_count,
                        "valid_rendered_toc_count": len(good_toc_entries),
                    },
                )
            )
            offending_rects.append(toc_region)

        # Verify right-edge alignment of page numbers within each TOC column
        toc_with_page = [
            e
            for e in good_toc_entries
            if (e["block"].toc_structure is not None) or bool(TOC_TRAILING_PAGE_RE.search(e["target_text"]))
        ]
        # Cluster into TOC columns by left-x proximity (within 65pt)
        cols: list[list[dict[str, Any]]] = []
        for e in sorted(toc_with_page, key=lambda item: item["rendered_bbox"].x):
            ex = e["rendered_bbox"].x
            placed = False
            for col in cols:
                if abs(ex - col[0]["rendered_bbox"].x) <= 65.0:
                    col.append(e)
                    placed = True
                    break
            if not placed:
                cols.append([e])

        for col in cols:
            if len(col) < 3:
                continue
            x1s = [e["rendered_bbox"].x1 for e in col]
            spread = max(x1s) - min(x1s)
            if spread > 2.5:
                col_box = _union_bboxes([e["rendered_bbox"] for e in col])
                issues.append(
                    _make_issue(
                        code="TOC_STRUCTURE_BROKEN",
                        severity="ERROR",
                        page_number=pno,
                        block_id=col[0]["block_id"],
                        bbox=col_box,
                        message=(
                            f"Cột số trang bên phải của mục lục bị lệch thẳng hàng ({spread:.1f} pt > 2.5 pt)."
                        ),
                        metrics={
                            "column_row_count": len(col),
                            "x1_min": round(min(x1s), 2),
                            "x1_max": round(max(x1s), 2),
                            "x1_spread_pt": round(spread, 2),
                        },
                    )
                )
                offending_rects.append(col_box)

    # ------------------------------------------------------------------
    # 3. OCCLUDED_TEXT_LEAK
    # ------------------------------------------------------------------
    orig_rgb = _render_page_rgb(orig_page, dpi=100)
    oh, ow = orig_rgb.shape[:2]

    for ent in entries:
        blk = ent["block"]
        bid = ent["block_id"]
        sb = blk.bbox_pt
        if sb.width < 6.0 or sb.height < 5.0 or not ent["target_text"].strip():
            continue
        if ent["line_count"] <= 0:
            continue
        ox0, oy0, ox1, oy1 = _bbox_to_px_slice(sb, orig_page.rect, ow, oh)
        if (ox1 - ox0) < 4 or (oy1 - oy0) < 4:
            continue
        patch = orig_rgb[oy0:oy1, ox0:ox1]
        flat = patch.reshape(-1, 3).astype(np.float32)
        patch_std = float(np.max(np.std(flat, axis=0)))
        patch_ptp = float(np.max(np.ptp(flat, axis=0)))
        if patch_std < 3.0 and patch_ptp < 10.0:
            rb = ent["rendered_bbox"]
            issues.append(
                _make_issue(
                    code="OCCLUDED_TEXT_LEAK",
                    severity="ERROR",
                    page_number=pno,
                    block_id=bid,
                    bbox=rb,
                    message=(
                        f"Khối {bid} nằm trên vùng trống/bị che hoàn toàn ở trang gốc "
                        f"(std={patch_std:.2f}, ptp={patch_ptp:.1f}) nhưng lại bị in lộ chữ dịch."
                    ),
                    metrics={"orig_patch_std": round(patch_std, 3), "orig_patch_ptp": round(patch_ptp, 2)},
                )
            )
            offending_rects.append(rb)

    # ------------------------------------------------------------------
    # 4. BORDER_OR_MARGIN_BREACH
    # ------------------------------------------------------------------
    page_w = float(loc_page.rect.width)
    vertical_borders = [
        seg for seg in page_info.border_segments if seg.width <= 4.0 and seg.height >= 12.0
    ]
    horizontal_borders = [
        seg for seg in page_info.border_segments if seg.height <= 4.0 and seg.width >= 20.0
    ]

    for ent in entries:
        blk = ent["block"]
        bid = ent["block_id"]
        sb = blk.bbox_pt
        orig_check_rects = ent["orig_lines"] if ent["orig_lines"] else [sb]

        if abs(blk.rotation_deg) <= 1.0:
            margin_breach_rects: list[BBoxPt] = []
            for lr in ent["rendered_lines"]:
                if (lr.x < 6.0 and sb.x >= 12.0) or (lr.x1 > page_w - 6.0 and sb.x1 <= page_w - 12.0):
                    margin_breach_rects.append(lr)
            if margin_breach_rects:
                mb_union = _union_bboxes(margin_breach_rects)
                issues.append(
                    _make_issue(
                        code="BORDER_OR_MARGIN_BREACH",
                        severity="ERROR",
                        page_number=pno,
                        block_id=bid,
                        bbox=mb_union,
                        message=(
                            f"Khối {bid} bị tràn sát mép trang giấy "
                            f"(x={mb_union.x:.1f}..{mb_union.x1:.1f} trên trang rộng {page_w:.1f} pt)."
                        ),
                        metrics={"kind": "page_margin", "page_width_pt": round(page_w, 2)},
                    )
                )
                offending_rects.append(mb_union)

        for seg_idx, seg in enumerate(vertical_borders):
            orig_crossed = any(
                (r.y1 > seg.y + 1.0 and r.y < seg.y1 - 1.0 and r.x < seg.x1 + 0.5 and r.x1 > seg.x - 0.5)
                for r in orig_check_rects
            )
            if orig_crossed:
                continue

            all_orig_left = all(r.x1 <= seg.x - 2.5 for r in orig_check_rects if r.y1 > seg.y and r.y < seg.y1)
            all_orig_right = all(r.x >= seg.x1 + 2.5 for r in orig_check_rects if r.y1 > seg.y and r.y < seg.y1)

            crossing_lines: list[BBoxPt] = []
            for lr in ent["rendered_lines"]:
                if not (seg.y1 > lr.y + 1.5 and seg.y < lr.y1 - 1.5):
                    continue
                spans_across = lr.x < seg.x - 1.0 and lr.x1 > seg.x1 + 1.0
                grazes_from_left = all_orig_left and lr.x < seg.x - 3.0 and lr.x1 >= seg.x - 0.8
                grazes_from_right = all_orig_right and lr.x1 > seg.x1 + 3.0 and lr.x <= seg.x1 + 0.8
                if spans_across or grazes_from_left or grazes_from_right:
                    crossing_lines.append(lr)
            if crossing_lines:
                cr_union = _union_bboxes(crossing_lines)
                issues.append(
                    _make_issue(
                        code="BORDER_OR_MARGIN_BREACH",
                        severity="ERROR",
                        page_number=pno,
                        block_id=bid,
                        bbox=cr_union,
                        message=(
                            f"Khối {bid} chạm hoặc tràn qua đường viền dọc của khung/bảng tại x={seg.x:.1f} pt."
                        ),
                        metrics={"kind": "vertical_border", "border_index": seg_idx, "border_x": round(seg.x, 2)},
                    )
                )
                offending_rects.append(cr_union)

        for h_idx, hseg in enumerate(horizontal_borders):
            orig_h_crossed = any(
                (r.x1 > hseg.x + 1.5 and r.x < hseg.x1 - 1.5 and r.y + 0.8 < hseg.y1 and r.y1 - 0.8 > hseg.y)
                for r in orig_check_rects
            )
            if orig_h_crossed:
                continue

            h_crossing_lines: list[BBoxPt] = []
            for lr in ent["rendered_lines"]:
                if not (hseg.x1 > lr.x + 2.0 and hseg.x < lr.x1 - 2.0):
                    continue
                if (lr.y + 1.4) < hseg.y1 and (lr.y1 - 0.9) > hseg.y:
                    h_crossing_lines.append(lr)
            if h_crossing_lines:
                h_union = _union_bboxes(h_crossing_lines)
                issues.append(
                    _make_issue(
                        code="BORDER_OR_MARGIN_BREACH",
                        severity="ERROR",
                        page_number=pno,
                        block_id=bid,
                        bbox=h_union,
                        message=(
                            f"Khối {bid} chạm hoặc cắt ngang đường kẻ ngang của khung/bảng tại y={hseg.y:.1f} pt."
                        ),
                        metrics={"kind": "horizontal_border", "border_index": h_idx, "border_y": round(hseg.y, 2)},
                    )
                )
                offending_rects.append(h_union)

    # ------------------------------------------------------------------
    # 5. TEXT_BLOCK_COLLISION (Line-level + Vietnamese Diacritic Headroom)
    # ------------------------------------------------------------------
    expanded_lines_per_entry: list[list[BBoxPt]] = []
    has_large_vi_diacritic: list[bool] = []
    for ent in entries:
        fs = ent["font_size_pt"]
        is_vi_dia = has_vietnamese_diacritic(ent["target_text"])
        has_large_vi_diacritic.append(fs >= 20.0 and is_vi_dia)
        top_pad = 1.5 if (fs >= 18.0 and is_vi_dia) else 0.0
        exp_lines: list[BBoxPt] = []
        for idx_l, lr in enumerate(ent["rendered_lines"]):
            if idx_l == 0 and top_pad > 0.0:
                exp_lines.append(BBoxPt(x=lr.x, y=lr.y - top_pad, width=lr.width, height=lr.height + top_pad))
            else:
                exp_lines.append(lr)
        expanded_lines_per_entry.append(exp_lines)

    n = len(entries)
    for i in range(n):
        ent_i = entries[i]
        sb_i: BBoxPt = ent_i["source_bbox"]
        rb_i: BBoxPt = ent_i["rendered_bbox"]
        for j in range(i + 1, n):
            ent_j = entries[j]
            sb_j: BBoxPt = ent_j["source_bbox"]
            rb_j: BBoxPt = ent_j["rendered_bbox"]

            # Detect if one is a large >=20pt Vietnamese diacritic heading directly below the other
            is_large_vi_above_pair = (
                (has_large_vi_diacritic[i] and sb_j.y < sb_i.y)
                or (has_large_vi_diacritic[j] and sb_i.y < sb_j.y)
            )
            pad_tol = -0.5 if is_large_vi_above_pair else -1.5

            hit_inters: list[BBoxPt] = []
            for ri in expanded_lines_per_entry[i]:
                for rj in expanded_lines_per_entry[j]:
                    if ri.intersects(rj, padding=pad_tol):
                        inter = _intersect_bbox(ri, rj)
                        if inter is not None and inter.area() > 0.5:
                            hit_inters.append(inter)

            if not hit_inters:
                continue

            orig_i = ent_i.get("orig_lines") or [sb_i]
            orig_j = ent_j.get("orig_lines") or [sb_j]
            originally_overlapping = any(
                oi.intersects(oj, padding=-1.0) for oi in orig_i for oj in orig_j
            )
            stayed_inside = sb_i.contains(rb_i, tolerance=2.5) and sb_j.contains(rb_j, tolerance=2.5)
            # Never blindly suppress collision when a large Vietnamese diacritic heading collides with line above!
            if originally_overlapping and stayed_inside and not is_large_vi_above_pair:
                continue

            hit_box = _union_bboxes(hit_inters)
            issues.append(
                _make_issue(
                    code="TEXT_BLOCK_COLLISION",
                    severity="ERROR",
                    page_number=pno,
                    block_id=ent_i["block_id"],
                    related_block_id=ent_j["block_id"],
                    bbox=hit_box,
                    message=(
                        f"Khối {ent_i['block_id']} va chạm chồng chữ với khối {ent_j['block_id']}"
                        + (" (dấu mũ tiêu đề lớn đâm vào dòng trên)." if is_large_vi_above_pair else ".")
                    ),
                    metrics={
                        "large_vi_diacritic_collision": is_large_vi_above_pair,
                        "inter_area_pt2": round(hit_box.area(), 2),
                    },
                )
            )
            offending_rects.append(hit_box)

    counts_by_code = dict(Counter(iss["code"] for iss in issues))
    error_count = sum(1 for iss in issues if iss["severity"] == "ERROR")
    warning_count = sum(1 for iss in issues if iss["severity"] == "WARNING")

    return {
        "page_number": pno,
        "issues": issues,
        "error_count": error_count,
        "warning_count": warning_count,
        "has_errors": error_count > 0,
        "offending_rects": offending_rects,
        "issue_counts_by_code": counts_by_code,
    }


def _audit_workspace_page_task(
    input_pdf_str: str,
    cleaned_pdf_str: str,
    draft_pdf_str: str,
    ws_dir: Path,
    doc_idx: int,
    pno: int,
    total_loc_pages: int,
    pinfo_opt: PageInfo | None,
    page_blks: list[TextBlockRecord],
    prev_page_rep: dict[str, Any],
    translations_map: dict[str, str],
    overrides_map: dict[str, dict[str, Any]],
    write_artifacts: bool,
) -> tuple[int, dict[str, Any], dict[str, Any]]:
    """Thread-safe per-page visual QA worker owning isolated fitz.Document handles."""
    with ExitStack() as stack:
        orig_doc = stack.enter_context(fitz.open(input_pdf_str))
        cleaned_doc = stack.enter_context(fitz.open(cleaned_pdf_str))
        loc_doc = stack.enter_context(fitz.open(draft_pdf_str))
        if orig_doc.is_encrypted or orig_doc.needs_pass:
            orig_doc.authenticate("")
        loc_page = loc_doc[doc_idx]
        cleaned_page = cleaned_doc[min(doc_idx, len(cleaned_doc) - 1)]
        orig_idx = (pno - 1) if (len(orig_doc) >= pno and len(orig_doc) != total_loc_pages) else doc_idx
        orig_page = orig_doc[min(orig_idx, len(orig_doc) - 1)]
        return _audit_loaded_page(
            orig_page=orig_page,
            cleaned_page=cleaned_page,
            loc_page=loc_page,
            ws_dir=ws_dir,
            pno=pno,
            pinfo_opt=pinfo_opt,
            page_blks=page_blks,
            prev_page_rep=prev_page_rep,
            translations_map=translations_map,
            overrides_map=overrides_map,
            write_artifacts=write_artifacts,
        )


def _audit_loaded_page(
    orig_page: fitz.Page,
    cleaned_page: fitz.Page,
    loc_page: fitz.Page,
    ws_dir: Path,
    pno: int,
    pinfo_opt: PageInfo | None,
    page_blks: list[TextBlockRecord],
    prev_page_rep: dict[str, Any],
    translations_map: dict[str, str],
    overrides_map: dict[str, dict[str, Any]],
    write_artifacts: bool,
) -> tuple[int, dict[str, Any], dict[str, Any]]:
    pinfo = pinfo_opt or PageInfo(
        page_number=pno,
        width_pt=float(loc_page.rect.width),
        height_pt=float(loc_page.rect.height),
    )
    active_blks = [b for b in page_blks if not is_bbox_protected(b.bbox_pt, pinfo.protected_mockup_zones)]
    prev_blocks_by_id = {
        str(b["block_id"]): b for b in prev_page_rep.get("blocks", []) if "block_id" in b
    }

    block_reports: list[dict[str, Any]] = []
    for blk in active_blks:
        ov = overrides_map.get(blk.block_id, {})
        custom_txt = ov.get("custom_text")
        if custom_txt is not None:
            if str(custom_txt).replace("\u200b", "").strip() == "":
                continue
            target_text = str(custom_txt)
        elif blk.str_id in translations_map and str(translations_map[blk.str_id]).strip() != "":
            target_text = str(translations_map[blk.str_id])
        elif blk.auto_locked and blk.locked_translation.strip() != "":
            target_text = blk.locked_translation
        else:
            target_text = blk.source_text
        if not target_text.replace("\u200b", "").strip():
            continue

        prev_b = prev_blocks_by_id.get(blk.block_id)
        if prev_b is not None:
            rep = {
                "block_id": blk.block_id,
                "str_id": blk.str_id,
                "font_key": prev_b.get("font_key", "sans_regular"),
                "auto_scale": float(prev_b.get("auto_scale", 1.0)),
                "effective_scale": float(prev_b.get("effective_scale", 1.0)),
                "font_size_pt": float(prev_b.get("font_size_pt", blk.font_size_pt)),
                "line_count": int(prev_b.get("line_count", 1)),
                "overflow": bool(prev_b.get("overflow", False)),
                "rendered_bbox": _bbox_from_any(prev_b["rendered_bbox"]),
                "rendered_line_rects": [
                    _bbox_from_any(r) for r in prev_b.get("rendered_line_rects", [])
                ],
                "source_bbox": blk.bbox_pt,
                "target_text": target_text,
            }
        else:
            rep = {
                "block_id": blk.block_id,
                "str_id": blk.str_id,
                "font_key": "sans_regular",
                "auto_scale": 1.0,
                "effective_scale": 1.0,
                "font_size_pt": blk.font_size_pt,
                "line_count": max(1, len(target_text.splitlines())),
                "overflow": False,
                "rendered_bbox": blk.bbox_pt,
                "rendered_line_rects": [],
                "source_bbox": blk.bbox_pt,
                "target_text": target_text,
            }
        block_reports.append(rep)

    qa_out = audit_page_visual_layout(
        orig_page=orig_page,
        cleaned_page=cleaned_page,
        loc_page=loc_page,
        page_info=pinfo,
        active_blocks=active_blks,
        block_reports=block_reports,
    )

    collision_pairs = [
        [iss["block_id"], iss["related_block_id"]]
        for iss in qa_out["issues"]
        if iss["code"] == "TEXT_BLOCK_COLLISION" and iss["block_id"] and iss["related_block_id"]
    ]
    collided_ids = {bid for pair in collision_pairs for bid in pair}

    offending_rects: list[BBoxPt] = list(qa_out["offending_rects"])
    min_scale = 1.0
    any_overflow = False
    any_low_scale = False
    serialized_blocks: list[dict[str, Any]] = []
    for rep in block_reports:
        sc = float(rep["auto_scale"])
        min_scale = min(min_scale, sc)
        is_over = bool(rep["overflow"])
        is_low = sc < 0.86
        is_col = rep["block_id"] in collided_ids
        if is_over:
            any_overflow = True
        if is_low:
            any_low_scale = True
        if is_over or is_low or is_col:
            offending_rects.append(rep["rendered_bbox"])
        serialized_blocks.append(
            {
                "block_id": rep["block_id"],
                "str_id": rep["str_id"],
                "font_key": rep["font_key"],
                "auto_scale": rep["auto_scale"],
                "effective_scale": rep["effective_scale"],
                "font_size_pt": rep["font_size_pt"],
                "line_count": rep["line_count"],
                "overflow": is_over,
                "collided": is_col,
                "rendered_bbox": rep["rendered_bbox"].to_dict(),
                "rendered_line_rects": [r.to_dict() for r in rep.get("rendered_line_rects", [])],
            }
        )

    page_warnings = qa_out["warning_count"]
    if any_low_scale:
        page_warnings += sum(1 for b in serialized_blocks if float(b["auto_scale"]) < 0.86)
    if any_overflow:
        page_warnings += sum(1 for b in serialized_blocks if b["overflow"])

    is_auto_pass = (not any_low_scale) and (not any_overflow) and (not qa_out["has_errors"])
    comp_webp_str = ""
    if is_auto_pass:
        status_label = "AUTO_VISUAL_PASS"
    else:
        status_label = "FLAGGED_FOR_VISION_QA"
        comp_path = ws_dir / "comparisons" / f"flagged_page_{pno:03d}.webp"
        if write_artifacts:
            save_flagged_comparison_webp(orig_page, loc_page, comp_path, offending_rects)
        comp_webp_str = str(comp_path) if (write_artifacts or comp_path.exists()) else ""

    page_payload = {
        "page_number": pno,
        "status": status_label,
        "min_scale": round(min_scale, 3),
        "overflow_count": sum(1 for b in serialized_blocks if b["overflow"]),
        "collision_pairs": collision_pairs,
        "error_count": qa_out["error_count"],
        "warning_count": page_warnings,
        "issue_counts_by_code": qa_out["issue_counts_by_code"],
        "layout_issues": qa_out["issues"],
        "comparison_webp": comp_webp_str,
        "blocks": serialized_blocks,
    }
    return pno, page_payload, {"errors": qa_out["error_count"], "warnings": page_warnings, "counts": qa_out["issue_counts_by_code"]}


def verify_workspace_layout(
    ws_dir: Path,
    page_numbers: list[int] | None = None,
    write_artifacts: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Audit rendered localized_draft.pdf against input_pdf and cleaned_base.pdf with 0-Token QA."""
    ws_dir = Path(ws_dir)
    state_path = ws_dir / "progress.json"
    if not state_path.exists():
        raise FileNotFoundError(f"Không tìm thấy progress.json tại: {ws_dir}")
    state = JobState.from_dict(json.loads(state_path.read_text(encoding="utf-8")))

    cleaned_pdf = ws_dir / "cleaned_base.pdf"
    draft_pdf = ws_dir / "localized_draft.pdf"
    if not cleaned_pdf.exists():
        raise FileNotFoundError(f"Chưa có cleaned_base.pdf tại {ws_dir}. Hãy chạy 'vietsub render' trước.")
    if not draft_pdf.exists():
        raise FileNotFoundError(f"Chưa có localized_draft.pdf tại {ws_dir}. Hãy chạy 'vietsub render' trước.")

    input_pdf = Path(state.input_pdf) if state.input_pdf else cleaned_pdf
    if not input_pdf.exists():
        input_pdf = cleaned_pdf

    qa_report_path = ws_dir / "06_Visual_QA_Report.json"
    existing_qa: dict[str, Any] = (
        json.loads(qa_report_path.read_text(encoding="utf-8")) if qa_report_path.exists() else {}
    )
    existing_pages_by_no: dict[int, dict[str, Any]] = {
        int(p["page_number"]): p for p in existing_qa.get("pages", []) if "page_number" in p
    }

    index_path = ws_dir / "cleaned_pages_index.json"
    with fitz.open(draft_pdf) as probe_doc:
        total_loc_pages = len(probe_doc)
    if index_path.exists():
        idx_data = json.loads(index_path.read_text(encoding="utf-8"))
        doc_page_numbers = [int(p) for p in idx_data.get("page_numbers", [])]
        if len(doc_page_numbers) != total_loc_pages:
            doc_page_numbers = list(range(1, total_loc_pages + 1))
    else:
        doc_page_numbers = list(range(1, total_loc_pages + 1))

    requested_set = set(page_numbers) if page_numbers is not None else None
    target_pnos = [p for p in doc_page_numbers if requested_set is None or p in requested_set]

    # Fast-path per-page cache check: cache hits ONLY if every requested page was freshly audited
    # under the exact current workspace fingerprint (partial runs never poison un-audited pages!).
    all_doc_fp = compute_qa_cache_fingerprint(ws_dir, doc_page_numbers)
    existing_page_fps: dict[str, str] = {}
    raw_page_fps = existing_qa.get("page_cache_fingerprints")
    if isinstance(raw_page_fps, dict):
        existing_page_fps = {str(k): str(v) for k, v in raw_page_fps.items()}
    elif existing_qa.get("qa_cache_fingerprint"):
        # Backward compatibility for full reports written before per-page fingerprint maps
        legacy_fp = str(existing_qa["qa_cache_fingerprint"])
        for p in existing_pages_by_no:
            existing_page_fps[str(p)] = legacy_fp

    if (
        not force
        and target_pnos
        and all(
            (p in existing_pages_by_no) and (existing_page_fps.get(str(p)) == all_doc_fp)
            for p in target_pnos
        )
    ):
        ordered_cached = [existing_pages_by_no[k] for k in sorted(existing_pages_by_no.keys())]
        sub_pages = [existing_pages_by_no[p] for p in target_pnos]
        agg_errors = sum(int(p.get("error_count", 0)) for p in sub_pages)
        agg_warnings = sum(int(p.get("warning_count", 0)) for p in sub_pages)
        agg_counts: Counter[str] = Counter()
        for p in sub_pages:
            for code, cnt in (p.get("issue_counts_by_code") or {}).items():
                agg_counts[code] += int(cnt)
        auto_pass_all = [p["page_number"] for p in ordered_cached if p.get("status") == "AUTO_VISUAL_PASS"]
        flagged_sub = [p["page_number"] for p in sub_pages if p.get("status") != "AUTO_VISUAL_PASS"]
        return {
            "passed": agg_errors == 0,
            "cache_hit": True,
            "error_count": agg_errors,
            "warning_count": agg_warnings,
            "issue_counts_by_code": dict(sorted(agg_counts.items())),
            "localized_pdf": str(draft_pdf),
            "draft_pdf": str(draft_pdf),
            "rendered_pages": [p["page_number"] for p in ordered_cached],
            "checked_pages": list(target_pnos),
            "auto_pass_pages": auto_pass_all,
            "flagged_pages": flagged_sub,
            "flagged_visual_pages": flagged_sub,
            "total_blocks_rendered": sum(len(p.get("blocks", [])) for p in ordered_cached),
            "pages": sub_pages if requested_set is not None else ordered_cached,
            "qa_report_path": str(qa_report_path),
            "qa_cache_fingerprint": all_doc_fp,
            "page_cache_fingerprints": existing_page_fps,
        }

    analysis_path = ws_dir / "01_Page_Analysis.json"
    pages_info: dict[int, PageInfo] = {}
    if analysis_path.exists():
        raw_pa = json.loads(analysis_path.read_text(encoding="utf-8"))
        for item in raw_pa.get("pages", []):
            pi = PageInfo.from_dict(item)
            pages_info[pi.page_number] = pi

    boxes_path = ws_dir / "layout_boxes.json"
    blocks_by_page: dict[int, list[TextBlockRecord]] = {}
    if boxes_path.exists():
        raw_boxes = json.loads(boxes_path.read_text(encoding="utf-8"))
        for b in raw_boxes.get("blocks", []):
            blk = TextBlockRecord.from_dict(b)
            blocks_by_page.setdefault(blk.page_number, []).append(blk)

    trans_path = ws_dir / "translations_map.json"
    translations_map: dict[str, str] = (
        json.loads(trans_path.read_text(encoding="utf-8")) if trans_path.exists() else {}
    )

    overrides_path = ws_dir / "layout_overrides.json"
    overrides_map: dict[str, dict[str, Any]] = (
        json.loads(overrides_path.read_text(encoding="utf-8")) if overrides_path.exists() else {}
    )

    updated_pages_by_no: dict[int, dict[str, Any]] = dict(existing_pages_by_no)
    checked_pages: list[int] = []
    total_errors = 0
    total_warnings = 0
    total_issue_counts: Counter[str] = Counter()

    target_pairs = [
        (doc_idx, pno)
        for doc_idx, pno in enumerate(doc_page_numbers)
        if requested_set is None or pno in requested_set
    ]

    if len(target_pairs) >= 4:
        max_workers = min(4, max(2, os.cpu_count() or 2), len(target_pairs))
        res_by_pno: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [
                pool.submit(
                    _audit_workspace_page_task,
                    str(input_pdf),
                    str(cleaned_pdf),
                    str(draft_pdf),
                    ws_dir,
                    doc_idx,
                    pno,
                    total_loc_pages,
                    pages_info.get(pno),
                    blocks_by_page.get(pno, []),
                    existing_pages_by_no.get(pno, {}),
                    translations_map,
                    overrides_map,
                    write_artifacts,
                )
                for doc_idx, pno in target_pairs
            ]
            for fut in futures:
                res_pno, page_payload, tally = fut.result()
                res_by_pno[res_pno] = (page_payload, tally)
        for _doc_idx, pno in target_pairs:
            page_payload, tally = res_by_pno[pno]
            updated_pages_by_no[pno] = page_payload
            checked_pages.append(pno)
            total_errors += tally["errors"]
            total_warnings += tally["warnings"]
            total_issue_counts.update(tally["counts"])
    else:
        with ExitStack() as stack:
            orig_doc = stack.enter_context(fitz.open(input_pdf))
            cleaned_doc = stack.enter_context(fitz.open(cleaned_pdf))
            loc_doc = stack.enter_context(fitz.open(draft_pdf))
            if orig_doc.is_encrypted or orig_doc.needs_pass:
                orig_doc.authenticate("")
            for doc_idx, pno in target_pairs:
                loc_page = loc_doc[doc_idx]
                cleaned_page = cleaned_doc[min(doc_idx, len(cleaned_doc) - 1)]
                orig_idx = (pno - 1) if (len(orig_doc) >= pno and len(orig_doc) != total_loc_pages) else doc_idx
                orig_page = orig_doc[min(orig_idx, len(orig_doc) - 1)]
                _, page_payload, tally = _audit_loaded_page(
                    orig_page=orig_page,
                    cleaned_page=cleaned_page,
                    loc_page=loc_page,
                    ws_dir=ws_dir,
                    pno=pno,
                    pinfo_opt=pages_info.get(pno),
                    page_blks=blocks_by_page.get(pno, []),
                    prev_page_rep=existing_pages_by_no.get(pno, {}),
                    translations_map=translations_map,
                    overrides_map=overrides_map,
                    write_artifacts=write_artifacts,
                )
                updated_pages_by_no[pno] = page_payload
                checked_pages.append(pno)
                total_errors += tally["errors"]
                total_warnings += tally["warnings"]
                total_issue_counts.update(tally["counts"])

    ordered_pages = [updated_pages_by_no[k] for k in sorted(updated_pages_by_no.keys())]
    auto_pass_pages = [p["page_number"] for p in ordered_pages if p.get("status") == "AUTO_VISUAL_PASS"]
    flagged_pages = [p["page_number"] for p in ordered_pages if p.get("status") != "AUTO_VISUAL_PASS"]

    agg_errors = sum(int(p.get("error_count", 0)) for p in ordered_pages) if requested_set is None else total_errors
    agg_warnings = sum(int(p.get("warning_count", 0)) for p in ordered_pages) if requested_set is None else total_warnings
    agg_counts: Counter[str] = Counter()
    for p in ordered_pages:
        if requested_set is not None and p["page_number"] not in requested_set:
            continue
        for code, cnt in (p.get("issue_counts_by_code") or {}).items():
            agg_counts[code] += int(cnt)

    checked_flagged = [
        p["page_number"]
        for p in ordered_pages
        if (requested_set is None or p["page_number"] in requested_set) and p.get("status") != "AUTO_VISUAL_PASS"
    ]
    passed = agg_errors == 0

    updated_page_fps = dict(existing_page_fps)
    for pno in checked_pages:
        updated_page_fps[str(pno)] = all_doc_fp
    all_pages_fresh = bool(ordered_pages) and all(
        updated_page_fps.get(str(p["page_number"])) == all_doc_fp for p in ordered_pages
    )

    report: dict[str, Any] = {
        "passed": passed,
        "cache_hit": False,
        "error_count": agg_errors,
        "warning_count": agg_warnings,
        "issue_counts_by_code": dict(sorted(agg_counts.items())),
        "localized_pdf": str(draft_pdf),
        "draft_pdf": str(draft_pdf),
        "rendered_pages": [p["page_number"] for p in ordered_pages],
        "checked_pages": checked_pages,
        "auto_pass_pages": auto_pass_pages,
        "flagged_pages": checked_flagged if requested_set is not None else flagged_pages,
        "flagged_visual_pages": checked_flagged if requested_set is not None else flagged_pages,
        "total_blocks_rendered": sum(len(p.get("blocks", [])) for p in ordered_pages),
        "pages": ordered_pages if requested_set is None else [updated_pages_by_no[p] for p in checked_pages],
        "qa_report_path": str(qa_report_path),
        "qa_cache_fingerprint": all_doc_fp if all_pages_fresh else "",
        "page_cache_fingerprints": updated_page_fps,
    }

    if write_artifacts:
        full_errors = sum(int(p.get("error_count", 0)) for p in ordered_pages)
        full_warnings = sum(int(p.get("warning_count", 0)) for p in ordered_pages)
        full_counts: Counter[str] = Counter()
        for p in ordered_pages:
            for code, cnt in (p.get("issue_counts_by_code") or {}).items():
                full_counts[code] += int(cnt)
        full_report_to_save = dict(report)
        full_report_to_save["passed"] = full_errors == 0
        full_report_to_save["error_count"] = full_errors
        full_report_to_save["warning_count"] = full_warnings
        full_report_to_save["issue_counts_by_code"] = dict(sorted(full_counts.items()))
        full_report_to_save["pages"] = ordered_pages
        full_report_to_save["flagged_pages"] = flagged_pages
        full_report_to_save["flagged_visual_pages"] = flagged_pages
        qa_report_path.write_text(
            json.dumps(full_report_to_save, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        state.flagged_visual_pages = sorted(flagged_pages)
        save_job_state(ws_dir, state)

    return report
