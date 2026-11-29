from __future__ import annotations

from typing import Any

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz

from vietsub_kit.models import BBoxPt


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


def _extract_nonempty_spans(text_blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    spans_out: list[dict[str, Any]] = []
    for block in text_blocks:
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                txt = str(span.get("text", "")).strip()
                raw_bbox = span.get("bbox")
                if not txt or not raw_bbox or len(raw_bbox) != 4:
                    continue
                x0, y0, x1, y1 = (float(raw_bbox[0]), float(raw_bbox[1]), float(raw_bbox[2]), float(raw_bbox[3]))
                if x1 <= x0 or y1 <= y0:
                    continue
                spans_out.append(
                    {
                        "text": txt,
                        "size": float(span.get("size", 10.0)),
                        "cx": (x0 + x1) * 0.5,
                        "cy": (y0 + y1) * 0.5,
                        "bbox": BBoxPt(x=x0, y=y0, width=x1 - x0, height=y1 - y0),
                    }
                )
    return spans_out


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
    1. Embedded card/board illustration image rects (4000 pt^2 <= area < 45% page area) that do not
       serve as backdrops for normal-sized (> 8.5 pt) rule paragraphs while callout/rule text exists outside.
    2. Framed vector/hybrid card mockup rects (4000 pt^2 <= area < 45% page area) containing >= 2 small
       internal text spans (font_size <= 8.5 pt) while callout/rule texts sit outside the rect.
    """
    page_rect = page.rect
    page_area = max(1.0, float(page_rect.width) * float(page_rect.height))
    max_zone_area = 0.45 * page_area
    min_zone_area = 4000.0
    min_side_pt = 40.0

    all_spans = _extract_nonempty_spans(text_blocks)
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

    # 1. Check embedded raster illustration rects
    for img_box in image_rects:
        area = img_box.area()
        if area < min_zone_area or area >= max_zone_area:
            continue
        if img_box.width < min_side_pt or img_box.height < min_side_pt:
            continue
        inside_spans, outside_spans = _partition_spans(img_box)
        if not outside_spans and inside_spans:
            continue
        small_inside = [s for s in inside_spans if s["size"] <= 8.55]
        large_inside = [s for s in inside_spans if s["size"] > 8.55]
        # Protect raster mockup if it has miniature overlaid text (>=2 small spans and majority small)
        # OR if it has no normal-sized overlaid body text at all (pure illustration / miniature labels).
        if not large_inside:
            detected.append(img_box)
        elif len(small_inside) >= 2 and len(small_inside) >= len(large_inside):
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
        # Ensure normal body callout boxes (predominantly >= 9.5 pt prose) are never mistaken for card mockups
        normal_prose_spans = [s for s in inside_spans if s["size"] >= 9.5 and len(s["text"]) > 25]
        if normal_prose_spans:
            continue
        if len(small_inside) >= len(inside_spans) * 0.5:
            detected.append(draw_box)

    return _deduplicate_zones(detected)
