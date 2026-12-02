from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import cv2
import numpy as np

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz

from vietsub_kit.models import BBoxPt, InlineIconRef

MIN_ICON_PT = 6.0
MAX_ICON_PT = 26.0
MULTI_SPACE_SPLIT_RE = re.compile(r" {2,}")


def _vertical_overlap_ratio(a: BBoxPt, b: BBoxPt) -> float:
    ov = max(0.0, min(a.y1, b.y1) - max(a.y, b.y))
    denom = min(a.height, b.height)
    if denom <= 0.0:
        return 0.0
    return ov / denom


def _union_bbox(a: BBoxPt, b: BBoxPt) -> BBoxPt:
    x0 = min(a.x, b.x)
    y0 = min(a.y, b.y)
    x1 = max(a.x1, b.x1)
    y1 = max(a.y1, b.y1)
    return BBoxPt(x=x0, y=y0, width=x1 - x0, height=y1 - y0)


def collect_page_small_graphics(page: fitz.Page) -> list[BBoxPt]:
    """Collect candidate small raster images and vector drawings on a page for inline icon matching."""
    raw_boxes: list[BBoxPt] = []

    # 1. Small inline raster images
    try:
        for img_info in page.get_image_info(xrefs=False):
            bbox = img_info.get("bbox")
            if not bbox or len(bbox) != 4:
                continue
            w = float(bbox[2]) - float(bbox[0])
            h = float(bbox[3]) - float(bbox[1])
            if 2.0 <= w <= MAX_ICON_PT + 1.0 and 2.0 <= h <= MAX_ICON_PT + 1.0:
                raw_boxes.append(BBoxPt(x=float(bbox[0]), y=float(bbox[1]), width=w, height=h))
    except Exception:
        pass

    # 2. Small vector drawings (circles, badges, resource symbols, dice pips)
    try:
        for drawing in page.get_drawings():
            rect = drawing.get("rect")
            if rect is None:
                continue
            w = float(rect.width)
            h = float(rect.height)
            # Ignore page borders, long rules/underlines, or microscopic specks
            if w <= 0.8 or h <= 0.8 or w > MAX_ICON_PT + 1.0 or h > MAX_ICON_PT + 1.0:
                continue
            if h < 2.5 and w > 10.0:
                continue
            if w < 2.5 and h > 10.0:
                continue
            raw_boxes.append(BBoxPt(x=float(rect.x0), y=float(rect.y0), width=w, height=h))
    except Exception:
        pass

    if not raw_boxes:
        return []

    # Merge overlapping/concentric sub-shapes belonging to a single composite icon
    merged = list(raw_boxes)
    changed = True
    while changed:
        changed = False
        next_merged: list[BBoxPt] = []
        used = [False] * len(merged)
        for i in range(len(merged)):
            if used[i]:
                continue
            cur = merged[i]
            for j in range(i + 1, len(merged)):
                if used[j]:
                    continue
                if cur.intersects(merged[j], padding=0.8):
                    candidate_union = _union_bbox(cur, merged[j])
                    if candidate_union.width <= MAX_ICON_PT + 1.5 and candidate_union.height <= MAX_ICON_PT + 1.5:
                        cur = candidate_union
                        used[j] = True
                        changed = True
            next_merged.append(cur)
        merged = next_merged

    # Keep only valid inline icon dimensions [6 pt .. 26 pt] and skip page-corner / margin frame ornaments
    pr = page.rect
    px0, py0, px1, py1 = float(pr.x0), float(pr.y0), float(pr.x1), float(pr.y1)
    edge_tight = 24.0
    corner_reach = 68.0
    valid: list[BBoxPt] = []
    for b in merged:
        if not (MIN_ICON_PT <= b.width <= MAX_ICON_PT and MIN_ICON_PT <= b.height <= MAX_ICON_PT):
            continue
        near_h_tight = (b.x < px0 + edge_tight) or (b.x1 > px1 - edge_tight)
        near_v_tight = (b.y < py0 + edge_tight) or (b.y1 > py1 - edge_tight)
        near_h_corner = (b.x < px0 + corner_reach) or (b.x1 > px1 - corner_reach)
        near_v_corner = (b.y < py0 + corner_reach) or (b.y1 > py1 - corner_reach)
        if (near_h_tight and near_v_corner) or (near_v_tight and near_h_corner):
            continue
        valid.append(b)
    valid.sort(key=lambda b: (b.y, b.x))
    return valid


def _clean_alpha_corners(rgba: np.ndarray) -> np.ndarray:
    """Adaptively remove uniform or textured paper/parchment background connected to the 4 outer edges,
    plus trim stray adjacent parenthesis/punctuation slivers touching extreme left/right borders."""
    h, w, ch = rgba.shape
    if ch != 4 or h < 6 or w < 6:
        return rgba

    # Sample the 1px outer perimeter ring
    border_px = np.concatenate(
        [rgba[0, :, :], rgba[h - 1, :, :], rgba[1 : h - 1, 0, :], rgba[1 : h - 1, w - 1, :]],
        axis=0,
    )
    opaque_border = border_px[border_px[:, 3] >= 240]
    if len(opaque_border) < max(8, int(len(border_px) * 0.5)):
        return rgba

    border_rgb = opaque_border[:, :3].astype(np.float32)
    bg_median = np.median(border_rgb, axis=0)
    border_dists = np.linalg.norm(border_rgb - bg_median.reshape(1, 3), axis=1)
    # Require >= 65% of outer perimeter pixels to match a coherent paper/parchment tint (dist <= 32)
    if float(np.percentile(border_dists, 65)) > 32.0:
        return rgba

    rgb_f = rgba[:, :, :3].astype(np.float32)
    dist_map = np.linalg.norm(rgb_f - bg_median.reshape(1, 1, 3), axis=2)

    # Adaptive border-connected paper mask (handles textured parchment with RGB variance up to ~32)
    bg_cand = ((dist_map <= 32.0) & (rgba[:, :, 3] >= 200)).astype(np.uint8)
    num_labels, labels = cv2.connectedComponents(bg_cand, connectivity=4)
    if num_labels <= 1:
        return rgba

    border_labels = set(np.unique(labels[0, :]).tolist())
    border_labels.update(np.unique(labels[h - 1, :]).tolist())
    border_labels.update(np.unique(labels[:, 0]).tolist())
    border_labels.update(np.unique(labels[:, w - 1]).tolist())
    border_labels.discard(0)
    if not border_labels:
        return rgba

    bg_mask = np.isin(labels, list(border_labels))
    # Only apply if meaningful foreground pixels remain
    if int(np.count_nonzero(~bg_mask)) < max(4, int(h * w * 0.05)):
        return rgba

    out = rgba.copy()
    out[bg_mask, 3] = 0

    # Gentle 1px anti-aliased edge feathering on transition pixels (32 < dist <= 46)
    dilated_bg = cv2.dilate(bg_mask.astype(np.uint8), np.ones((3, 3), dtype=np.uint8), iterations=1).astype(bool)
    edge_ring = dilated_bg & (~bg_mask) & (dist_map <= 46.0)
    if np.any(edge_ring):
        t = np.clip((dist_map[edge_ring] - 30.0) / 16.0, 0.0, 1.0)
        out[edge_ring, 3] = np.minimum(out[edge_ring, 3], (t * 255.0).astype(np.uint8))

    # Trim disconnected narrow punctuation slivers (e.g. "(" or ")" clipped at extreme left/right 2px border)
    fg_bin = (out[:, :, 3] > 32).astype(np.uint8)
    n_fg, fg_labels, fg_stats, _ = cv2.connectedComponentsWithStats(fg_bin, connectivity=8)
    if n_fg > 2:
        total_fg_area = int(np.count_nonzero(fg_bin))
        cx0, cx1 = int(w * 0.22), int(w * 0.78)
        for lbl in range(1, n_fg):
            lx = int(fg_stats[lbl, cv2.CC_STAT_LEFT])
            lw = int(fg_stats[lbl, cv2.CC_STAT_WIDTH])
            larea = int(fg_stats[lbl, cv2.CC_STAT_AREA])
            touches_lr = (lx <= 1) or (lx + lw >= w - 1)
            outside_center = (lx + lw <= cx0) or (lx >= cx1)
            if touches_lr and outside_center and lw <= max(3, int(w * 0.18)) and larea < total_fg_area * 0.22:
                out[fg_labels == lbl, 3] = 0

    return out


def _render_icon_png(page: fitz.Page, icon_bbox: BBoxPt, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    clip = fitz.Rect(
        icon_bbox.x - 0.6,
        icon_bbox.y - 0.6,
        icon_bbox.x1 + 0.6,
        icon_bbox.y1 + 0.6,
    ) & page.rect
    scale = 300.0 / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=True)
    if pix.width <= 0 or pix.height <= 0:
        return
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n).copy()
    if pix.n == 4:
        arr = _clean_alpha_corners(arr)
        bgra = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGRA)
        cv2.imwrite(str(out_path), bgra)
    else:
        pix.save(str(out_path))


def _split_spans_around_enclosed_icons(
    span_items: list[dict[str, Any]],
    icons: list[BBoxPt],
) -> list[dict[str, Any]]:
    """Handle single spans that left multi-space gaps for an inline icon drawn inside the span's bbox."""
    current = list(span_items)
    for icon in icons:
        icon_cx = icon.x + icon.width * 0.5
        updated: list[dict[str, Any]] = []
        for sp in current:
            sx0, sx1 = sp["x0"], sp["x1"]
            txt = sp["text"]
            if sx0 + 2.0 < icon_cx < sx1 - 2.0 and "  " in txt and (sx1 - sx0) > icon.width:
                rel = (icon_cx - sx0) / max(1.0, sx1 - sx0)
                approx_idx = int(round(rel * len(txt)))
                best_match = None
                best_dist = 10**9
                for m in MULTI_SPACE_SPLIT_RE.finditer(txt):
                    mid = (m.start() + m.end()) // 2
                    dist = abs(mid - approx_idx)
                    if dist < best_dist:
                        best_dist = dist
                        best_match = m
                if best_match is not None:
                    left_txt = txt[: best_match.start()] + " "
                    right_txt = " " + txt[best_match.end() :]
                    updated.append({"kind": "span", "x0": sx0, "x1": icon.x, "text": left_txt})
                    updated.append({"kind": "span", "x0": icon.x1, "x1": sx1, "text": right_txt})
                    continue
            updated.append(sp)
        current = updated
    return current


def detect_and_extract_inline_icons(
    page: fitz.Page,
    line_bbox: BBoxPt,
    spans: list[dict[str, Any]],
    assets_dir: Path,
    page_num: int,
    icon_counter_start: int = 1,
    candidate_graphics: list[BBoxPt] | None = None,
) -> tuple[str, list[InlineIconRef]]:
    """Detect inline icons overlapping a text line, export 300 DPI PNGs, and splice [ICON_Pxx_yy] tokens."""
    span_items: list[dict[str, Any]] = []
    for sp in spans:
        txt = str(sp.get("text", ""))
        if not txt:
            continue
        raw_bbox = sp.get("bbox")
        if raw_bbox and len(raw_bbox) == 4:
            x0, x1 = float(raw_bbox[0]), float(raw_bbox[2])
        else:
            x0, x1 = line_bbox.x, line_bbox.x1
        span_items.append({"kind": "span", "x0": x0, "x1": x1, "text": txt})

    if not span_items:
        return "", []

    min_span_x = min(s["x0"] for s in span_items)
    max_span_x = max(s["x1"] for s in span_items)

    graphics = candidate_graphics if candidate_graphics is not None else collect_page_small_graphics(page)

    matched_boxes: list[BBoxPt] = []
    max_side_gap_pt = 20.0
    for gbox in graphics:
        if _vertical_overlap_ratio(gbox, line_bbox) < 0.5:
            continue
        # Must sit horizontally between spans on this line OR right next to the first/last span
        between_spans = gbox.x >= min_span_x - 2.0 and gbox.x1 <= max_span_x + 2.0
        adjacent_left = (min_span_x - gbox.x1) >= -2.0 and (min_span_x - gbox.x1) <= max_side_gap_pt
        adjacent_right = (gbox.x - max_span_x) >= -2.0 and (gbox.x - max_span_x) <= max_side_gap_pt
        if between_spans or adjacent_left or adjacent_right:
            matched_boxes.append(gbox)

    if not matched_boxes:
        span_items.sort(key=lambda item: item["x0"])
        return "".join(s["text"] for s in span_items), []

    matched_boxes.sort(key=lambda b: b.x)
    span_items = _split_spans_around_enclosed_icons(span_items, matched_boxes)

    assets_dir.mkdir(parents=True, exist_ok=True)
    rel_prefix = assets_dir.name or "assets"

    icon_refs: list[InlineIconRef] = []
    timeline: list[dict[str, Any]] = list(span_items)

    for offset, ibox in enumerate(matched_boxes):
        idx = icon_counter_start + offset
        token = f"[ICON_P{page_num:02d}_{idx:02d}]"
        filename = f"icon_p{page_num:02d}_{idx:02d}.png"
        out_png = assets_dir / filename
        _render_icon_png(page, ibox, out_png)

        ref = InlineIconRef(
            token=token,
            asset_rel_path=f"{rel_prefix}/{filename}",
            width_pt=round(ibox.width, 2),
            height_pt=round(ibox.height, 2),
            orig_bbox_pt=ibox,
        )
        icon_refs.append(ref)
        timeline.append({"kind": "icon", "x0": ibox.x, "x1": ibox.x1, "text": token})

    timeline.sort(key=lambda item: item["x0"])

    parts: list[str] = []
    for i, item in enumerate(timeline):
        piece = item["text"]
        if item["kind"] == "icon":
            if parts:
                prev = parts[-1]
                if prev and not prev[-1].isspace() and prev[-1] not in "([{\"'“/-":
                    parts.append(" ")
            parts.append(piece)
            if i + 1 < len(timeline):
                nxt = timeline[i + 1]["text"]
                if nxt and not nxt[0].isspace() and nxt[0] not in ".,;:!?)]}\"'”/-":
                    parts.append(" ")
        else:
            parts.append(piece)

    return "".join(parts), icon_refs
