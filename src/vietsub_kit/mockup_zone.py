from __future__ import annotations

import re
from typing import Any

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz

from vietsub_kit.models import BBoxPt

_STAT_OR_BADGE_RE = re.compile(r"^[+\-]?\d+[+%]?$")


def is_inside_mockup_zone(bbox: BBoxPt, zones: list[BBoxPt]) -> bool:
    """Return True if the center point of bbox lies inside any protected mockup zone."""
    if not zones:
        return False
    cx = bbox.x + bbox.width * 0.5
    cy = bbox.y + bbox.height * 0.5
    for zone in zones:
        if zone.x <= cx <= zone.x1 and zone.y <= cy <= zone.y1:
            return True
    return False


def _extract_nonempty_spans_and_lines(
    text_blocks: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    spans_out: list[dict[str, Any]] = []
    lines_out: list[dict[str, Any]] = []
    for block in text_blocks:
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines", []):
            line_spans: list[dict[str, Any]] = []
            for span in line.get("spans", []):
                txt = str(span.get("text", "")).strip()
                raw_bbox = span.get("bbox")
                if not txt or not raw_bbox or len(raw_bbox) != 4:
                    continue
                x0, y0, x1, y1 = (float(raw_bbox[0]), float(raw_bbox[1]), float(raw_bbox[2]), float(raw_bbox[3]))
                if x1 <= x0 or y1 <= y0:
                    continue
                sp_rec = {
                    "text": txt,
                    "size": float(span.get("size", 10.0)),
                    "cx": (x0 + x1) * 0.5,
                    "cy": (y0 + y1) * 0.5,
                    "bbox": BBoxPt(x=x0, y=y0, width=x1 - x0, height=y1 - y0),
                }
                spans_out.append(sp_rec)
                line_spans.append(sp_rec)

            if line_spans:
                lx0 = min(s["bbox"].x for s in line_spans)
                ly0 = min(s["bbox"].y for s in line_spans)
                lx1 = max(s["bbox"].x1 for s in line_spans)
                ly1 = max(s["bbox"].y1 for s in line_spans)
                full_txt = " ".join(s["text"] for s in line_spans).strip()
                dom_size = max(line_spans, key=lambda s: len(s["text"]))["size"]
                lines_out.append(
                    {
                        "text": full_txt,
                        "size": dom_size,
                        "bbox": BBoxPt(x=lx0, y=ly0, width=lx1 - lx0, height=ly1 - ly0),
                    }
                )
    return spans_out, lines_out


def _is_normal_body_prose(text: str, size: float) -> bool:
    if size < 8.8:
        return False
    stripped = text.strip()
    return len(stripped) >= 22 or len(stripped.split()) >= 4


def _resolve_tight_image_boxes(page: fitz.Page, fallback_image_rects: list[BBoxPt]) -> list[BBoxPt]:
    """Prefer real image XObjects (xref > 0) over bloated drop-shadow wrapper layers (xref == 0)."""
    real_boxes: list[BBoxPt] = []
    shadow_boxes: list[BBoxPt] = []
    try:
        for info in page.get_image_info(xrefs=True):
            bb = info.get("bbox")
            if not bb or len(bb) != 4:
                continue
            x0, y0, x1, y1 = (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))
            w, h = x1 - x0, y1 - y0
            if w <= 1.0 or h <= 1.0:
                continue
            box = BBoxPt(x=x0, y=y0, width=w, height=h)
            if int(info.get("xref", 0)) > 0:
                real_boxes.append(box)
            else:
                shadow_boxes.append(box)
    except Exception:
        return list(fallback_image_rects)

    if not real_boxes and not shadow_boxes:
        return list(fallback_image_rects)

    kept_shadows: list[BBoxPt] = []
    for sh in shadow_boxes:
        wraps_real = False
        sh_area = max(1.0, sh.area())
        for rb in real_boxes:
            if sh.contains(rb, tolerance=2.0) and rb.area() >= 4000.0 and (rb.area() / sh_area) >= 0.65:
                margin_l = rb.x - sh.x
                margin_r = sh.x1 - rb.x1
                margin_t = rb.y - sh.y
                margin_b = sh.y1 - rb.y1
                if max(margin_l, margin_r, margin_t, margin_b) <= 28.0:
                    wraps_real = True
                    break
        if not wraps_real:
            kept_shadows.append(sh)

    return real_boxes + kept_shadows


def _trim_zone_away_from_external_prose(
    zone: BBoxPt,
    all_lines: list[dict[str, Any]],
) -> BBoxPt | None:
    """Trim drop-shadow or unclipped-image padding off any edge that intrudes into external rulebook prose."""
    cur = zone
    orig_area = max(1.0, zone.area())
    pad = 1.2

    for _ in range(4):
        changed = False
        for ln in all_lines:
            if not _is_normal_body_prose(ln["text"], ln["size"]):
                continue
            lb: BBoxPt = ln["bbox"]
            if not cur.intersects(lb):
                continue
            # Only trim against prose lines that extend clearly OUTSIDE the zone (external body text)
            if cur.contains(lb, tolerance=3.0):
                continue

            # Compute minimal single-edge trim to clear this external prose line
            candidates: list[tuple[float, BBoxPt]] = []
            # Trim left edge rightward past lb.x1 (only if prose starts left of zone)
            if lb.x < cur.x and lb.x1 < cur.x1 - 30.0:
                shift = (lb.x1 + pad) - cur.x
                if 0.0 < shift <= cur.width * 0.48:
                    candidates.append((shift, BBoxPt(x=lb.x1 + pad, y=cur.y, width=cur.x1 - (lb.x1 + pad), height=cur.height)))
            # Trim right edge leftward before lb.x (only if prose extends right of zone)
            if lb.x1 > cur.x1 and lb.x > cur.x + 30.0:
                shift = cur.x1 - (lb.x - pad)
                if 0.0 < shift <= cur.width * 0.48:
                    candidates.append((shift, BBoxPt(x=cur.x, y=cur.y, width=(lb.x - pad) - cur.x, height=cur.height)))
            # Trim top edge downward past lb.y1 (only if prose starts above or on clipped top padding)
            if lb.y1 < cur.y1 - 30.0 and (lb.y < cur.y + 55.0):
                shift = (lb.y1 + pad) - cur.y
                if 0.0 < shift <= cur.height * 0.55:
                    candidates.append((shift, BBoxPt(x=cur.x, y=lb.y1 + pad, width=cur.width, height=cur.y1 - (lb.y1 + pad))))
            # Trim bottom edge upward before lb.y
            if lb.y > cur.y + 30.0 and (lb.y1 > cur.y1 - 55.0):
                shift = cur.y1 - (lb.y - pad)
                if 0.0 < shift <= cur.height * 0.55:
                    candidates.append((shift, BBoxPt(x=cur.x, y=cur.y, width=cur.width, height=(lb.y - pad) - cur.y)))

            if candidates:
                _, best = min(candidates, key=lambda item: item[0])
                if best.width >= 35.0 and best.height >= 35.0 and best.area() >= orig_area * 0.35:
                    cur = best
                    changed = True
        if not changed:
            break

    if cur.width < 35.0 or cur.height < 35.0:
        return None
    return cur


def _deduplicate_zones(zones: list[BBoxPt]) -> list[BBoxPt]:
    if len(zones) <= 1:
        return zones
    # Sort largest area first so outer card frames absorb nested art sub-frames
    ordered = sorted(zones, key=lambda b: b.area(), reverse=True)
    kept: list[BBoxPt] = []
    for cand in ordered:
        if any(existing.contains(cand, tolerance=3.0) for existing in kept):
            continue
        kept.append(cand)
    kept.sort(key=lambda b: (b.y, b.x))
    return kept


def find_protected_mockup_zones(
    page: fitz.Page,
    text_blocks: list[dict[str, Any]],
    image_rects: list[BBoxPt],
    drawing_rects: list[BBoxPt],
) -> list[BBoxPt]:
    """Detect Component Mockup / Card Anatomy zones whose miniature internal text must stay untouched.

    Matches:
    1. Embedded card/board illustration image rects (4000 pt^2 <= area < 45% page area) after discarding
       bloated xref==0 drop-shadow layers and trimming margins away from adjacent external rulebook prose.
    2. Framed vector/hybrid card mockup rects (4000 pt^2 <= area < 45% page area) containing >= 2 small
       internal text spans (font_size <= 8.5 pt) while callout/rule texts sit outside the rect.
    """
    page_rect = page.rect
    page_area = max(1.0, float(page_rect.width) * float(page_rect.height))
    max_zone_area = 0.45 * page_area
    min_zone_area = 4000.0
    min_side_pt = 40.0

    all_spans, all_lines = _extract_nonempty_spans_and_lines(text_blocks)
    resolved_images = _resolve_tight_image_boxes(page, image_rects)
    detected: list[BBoxPt] = []

    def _partition_spans(rect: BBoxPt) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        inside: list[dict[str, Any]] = []
        outside: list[dict[str, Any]] = []
        for sp in all_spans:
            if rect.x <= sp["cx"] <= rect.x1 and rect.y <= sp["cy"] <= rect.y1:
                inside.append(sp)
            else:
                outside.append(sp)
        return inside, outside

    # 1. Check embedded raster illustration rects (tight xref>0 artwork, trimmed against external prose)
    for raw_img_box in resolved_images:
        area = raw_img_box.area()
        if area < min_zone_area or area >= max_zone_area:
            continue
        if raw_img_box.width < min_side_pt or raw_img_box.height < min_side_pt:
            continue

        img_box = _trim_zone_away_from_external_prose(raw_img_box, all_lines)
        if img_box is None or img_box.area() < min_zone_area:
            continue

        inside_spans, outside_spans = _partition_spans(img_box)
        if not outside_spans and inside_spans:
            continue

        small_inside = [s for s in inside_spans if s["size"] <= 8.55]
        large_inside = [s for s in inside_spans if s["size"] > 8.55]
        badge_or_stat_inside = [s for s in large_inside if _STAT_OR_BADGE_RE.match(s["text"].strip())]

        # Never protect a background texture box that sits behind normal-sized rulebook prose paragraphs
        body_prose_inside = [
            ln for ln in all_lines
            if _is_normal_body_prose(ln["text"], ln["size"]) and img_box.contains(ln["bbox"], tolerance=3.0)
        ]
        if body_prose_inside and not (len(small_inside) >= 2 and len(small_inside) > len(body_prose_inside)):
            continue

        # Protect raster mockup if:
        # (a) pure SCAN page (no PDF vector spans anywhere on page -> preserve card artwork from OCR/inpaint), OR
        # (b) contains miniature card/location text (<=8.55pt) with no body prose, OR
        # (c) board/card diagram containing >=2 numeric stat/callout badges with no body prose.
        # Pure 0-text illustrations on VECTOR/HYBRID pages belong in graphic_obstacles (never blocking prose redaction!).
        if not all_spans:
            detected.append(img_box)
        elif len(small_inside) >= 1:
            detected.append(img_box)
        elif len(badge_or_stat_inside) >= 2:
            detected.append(img_box)

    # 2. Check explicit framed vector card/component mockup rects
    for draw_box in drawing_rects:
        area = draw_box.area()
        if area < min_zone_area or area >= max_zone_area:
            continue
        if draw_box.width < min_side_pt or draw_box.height < min_side_pt:
            continue
        inside_spans, outside_spans = _partition_spans(draw_box)
        if not outside_spans:
            continue
        small_inside = [s for s in inside_spans if s["size"] <= 8.55]
        if len(small_inside) < 2:
            continue
        normal_prose_spans = [s for s in inside_spans if s["size"] >= 9.5 and len(s["text"]) > 25]
        if normal_prose_spans:
            continue
        if len(small_inside) >= len(inside_spans) * 0.5:
            detected.append(draw_box)

    return _deduplicate_zones(detected)
