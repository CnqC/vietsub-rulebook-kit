from __future__ import annotations

import json
import math
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from typing import Any

import numpy as np

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz

from vietsub_kit.entity_guard import classify_auto_locked_string
from vietsub_kit.inline_icons import (
    MAX_ICON_PT,
    MIN_ICON_PT,
    collect_page_small_graphics,
    detect_and_extract_inline_icons,
)
from vietsub_kit.mockup_zone import find_protected_mockup_zones, is_inside_mockup_zone
from vietsub_kit.models import (
    BBoxPt,
    GameContextProfile,
    GlossaryDoc,
    InlineIconRef,
    JobState,
    PageInfo,
    TextBlockRecord,
)
from vietsub_kit.naming import build_output_filename, infer_game_and_doctype
from vietsub_kit.workspace import get_bundled_root, load_matching_glossary, now_iso, save_job_state

import threading

_OPTICAL_FONT_TLS = threading.local()
_ICON_TOKEN_STRIP_RE = re.compile(r"\[ICON_[A-Za-z0-9_.-]+\]")
DECORATIVE_DINGBAT_FONT_RE = re.compile(
    r"(whirligig|wingdings|zapfdingbats|webdings|ornament|fleuron|dingbat|pictograph)",
    re.IGNORECASE,
)


def _get_optical_ref_fonts() -> dict[str, fitz.Font]:
    """Return thread-local BeVietnamPro fitz.Font instances for optical width calibration."""
    cached = getattr(_OPTICAL_FONT_TLS, "fonts", None)
    if isinstance(cached, dict) and cached:
        return cached
    fonts_dir = get_bundled_root() / "fonts"
    mapping = {
        "regular": "BeVietnamPro-Regular.ttf",
        "bold": "BeVietnamPro-Bold.ttf",
        "italic": "BeVietnamPro-Italic.ttf",
        "bold_italic": "BeVietnamPro-BoldItalic.ttf",
    }
    loaded: dict[str, fitz.Font] = {}
    for k, fname in mapping.items():
        fpath = fonts_dir / fname
        if fpath.exists():
            try:
                loaded[k] = fitz.Font(fontfile=str(fpath))
            except Exception:
                pass
    _OPTICAL_FONT_TLS.fonts = loaded
    return loaded


def _detect_column_gutters(
    raw_lines: list[dict[str, Any]],
    page_width: float,
) -> list[tuple[float, float]]:
    """Detect clear vertical whitespace gutters separating 2+ text columns on a page."""
    if page_width < 200.0 or len(raw_lines) < 4:
        return []

    horiz_lines = [
        ln
        for ln in raw_lines
        if abs(float(ln.get("rotation_deg", 0.0))) <= 1.0
        and ln["bbox"].width >= 22.0
        and ln["bbox"].width <= page_width * 0.56
    ]
    if len(horiz_lines) < 4:
        return []

    x_lo = max(10, int(math.floor(page_width * 0.16)))
    x_hi = min(int(math.ceil(page_width)) - 10, int(math.ceil(page_width * 0.84)))
    if x_hi <= x_lo + 10:
        return []

    # Pre-filter side-by-side pairs (same/nearby vertical band) to prove genuine multi-column layout
    side_pairs: list[tuple[float, float, float, float]] = []
    for i, a in enumerate(horiz_lines):
        ba: BBoxPt = a["bbox"]
        for j in range(i + 1, len(horiz_lines)):
            b = horiz_lines[j]
            bb: BBoxPt = b["bbox"]
            if _vertical_overlap_ratio(ba, bb) < 0.35:
                continue
            left_b, right_b = (ba, bb) if ba.x <= bb.x else (bb, ba)
            gap = right_b.x - left_b.x1
            if gap >= 9.0:
                side_pairs.append((left_b.x1, right_b.x, min(ba.y, bb.y), max(ba.y1, bb.y1)))

    if len(side_pairs) < 2:
        return []

    # Only lines sitting inside the vertical band of multi-column rows can invalidate a column gutter
    # (so centered headings/captions/footers above or below the 2-column body never erase the gutter!)
    band_y0 = min(sp[2] for sp in side_pairs) - 2.0
    band_y1 = max(sp[3] for sp in side_pairs) + 2.0
    col_band_lines = [
        ln for ln in horiz_lines if ln["bbox"].y1 > band_y0 and ln["bbox"].y < band_y1
    ]

    free_xs: list[int] = []
    for x in range(x_lo, x_hi + 1):
        xf = float(x)
        crossed = sum(1 for ln in col_band_lines if ln["bbox"].x + 2.0 < xf < ln["bbox"].x1 - 2.0)
        if crossed > 0:
            continue
        pair_votes = sum(1 for lx1, rx0, _y0, _y1 in side_pairs if lx1 - 1.0 <= xf <= rx0 + 1.0)
        if pair_votes >= 2:
            free_xs.append(x)

    if not free_xs:
        return []

    gutters: list[tuple[float, float]] = []
    run_start = free_xs[0]
    run_prev = free_xs[0]
    for x in free_xs[1:]:
        if x == run_prev + 1:
            run_prev = x
        else:
            if (run_prev - run_start + 1) >= 8:
                gutters.append((float(run_start), float(run_prev)))
            run_start = x
            run_prev = x
    if (run_prev - run_start + 1) >= 8:
        gutters.append((float(run_start), float(run_prev)))
    return gutters


def _crosses_gutter(x_left: float, x_right: float, gutters: list[tuple[float, float]]) -> bool:
    """Return True if a horizontal bridge [x_left, x_right] crosses any detected column gutter."""
    lo, hi = (x_left, x_right) if x_left <= x_right else (x_right, x_left)
    for gx0, gx1 in gutters:
        g_mid = (gx0 + gx1) * 0.5
        if lo <= g_mid <= hi:
            return True
    return False


def _column_index_for_x(cx: float, gutters: list[tuple[float, float]]) -> int:
    return sum(1 for gx0, gx1 in gutters if cx > (gx0 + gx1) * 0.5)

APPENDIX_HINT_RE = re.compile(
    r"\b(appendix|card|cards|almanac|compendium|reference|index|glossary|birds?|animals?|projects?|deck|promo)\b",
    re.IGNORECASE,
)
INDEX_HINT_RE = re.compile(r"\b(index|glossary|register)\b", re.IGNORECASE)
TITLE_SMALL_WORDS = {"of", "the", "and", "in", "on", "to", "for", "at", "by", "with", "a", "an", "de", "von", "la", "le"}
NON_CARD_RULE_HEADERS = {
    "setup",
    "overview",
    "introduction",
    "components",
    "gameplay",
    "scoring",
    "end of game",
    "game end",
    "example",
    "examples",
    "note",
    "notes",
    "important",
    "round",
    "turn",
    "phase",
    "action",
    "actions",
    "summary",
    "solo mode",
    "credits",
    "rules",
    "rulebook",
}
CANDIDATE_STOPWORDS = {
    "the",
    "and",
    "for",
    "you",
    "your",
    "with",
    "from",
    "this",
    "that",
    "each",
    "when",
    "if",
    "then",
    "into",
    "only",
    "must",
    "may",
    "all",
    "any",
    "one",
    "two",
    "three",
    "four",
    "five",
    "have",
    "has",
    "are",
    "can",
    "not",
    "other",
    "more",
    "than",
}
CAP_TERM_RE = re.compile(r"\b[A-Z][A-Za-z0-9'-]{2,}(?:\s+[A-Z][A-Za-z0-9'-]{2,}){0,2}\b")
BULLET_START_RE = re.compile(r"^(?:[•●▪▸◦◆►➢→❖✦\-–—*]|\d+[\.\)]|[A-Z][\.\)])\s+")
DOT_LEADER_RUN_RE = re.compile(r"(?:\.{4,}|(?:\.\s+){3,}\.)")
TOC_TRAILING_PAGE_RE = re.compile(
    r"^(.*?\S)\s*((?:\.{4,}|(?:\.\s+){3,}\.))\s*(\d+(?:\s*[,–\-]\s*\d+)*)\s*$"
)
TOC_TRAILING_DOTS_RE = re.compile(r"^(.*?\S)\s*((?:\.{4,}|(?:\.\s+){3,}\.))\s*$")
TOC_PAGE_NUM_RE = re.compile(r"^\d+(?:\s*[,–\-]\s*\d+)*$")
TOC_PREFIX_RE = re.compile(r"^(?:\d{1,2}\.|[IVX]{1,4}\.|[A-Z]\.)$")
TOC_INLINE_PREFIX_RE = re.compile(r"^(\d{1,2}\.|[IVX]{1,4}\.|[A-Z]\.)\s+(.+)$")
DOT_LEADER_LINE_RE = re.compile(r"(?:\.{4,}|(?:\.\s+){3,}\.)\s*\d+(?:\s*[,–\-]\s*\d+)*\s*$")
CREDIT_ROLE_LINE_RE = re.compile(r"^[A-Z][A-Za-z0-9 &/\-]{1,28}:\s+\S")
PAREN_COUNT_END_RE = re.compile(r"\(\d+\)\s*$")
ITEM_QTY_START_RE = re.compile(r"^\d+[\s\xa0]+[A-Za-z]")
KNOWN_CATEGORIES = {"BODY", "HEADING", "CALLOUT", "TABLE_CELL", "CARD_NAME", "PROPER_NOUN_INDEX", "TOC_ROW"}


def _escape_tsv_field(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ").replace("\n", "\\n")


def _unescape_tsv_field(text: str) -> str:
    return text.replace("\\n", "\n")


def _color_int_to_rgb(color_val: int) -> tuple[int, int, int]:
    c = int(color_val) & 0xFFFFFF
    return ((c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF)


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{r:02X}{g:02X}{b:02X}"


def _luminance(r: float, g: float, b: float) -> float:
    return 0.299 * r + 0.587 * g + 0.114 * b


def _is_bold_span(font_name: str, flags: int) -> bool:
    if (flags & 16) != 0:
        return True
    low = font_name.lower()
    return any(tok in low for tok in ("bold", "black", "heavy", "demi", "semibold", "extrabold", "-bd", "hebo", "tibo", "cobo"))


def _is_italic_span(font_name: str, flags: int) -> bool:
    if (flags & 2) != 0:
        return True
    low = font_name.lower()
    return any(tok in low for tok in ("italic", "oblique", "-it", "heit", "tiit", "coit", "hebi", "tibi"))


def _is_serif_font(font_name: str, flags: int) -> bool:
    low = font_name.lower()
    if "sans" in low or "helvetica" in low or "arial" in low:
        return False
    if (flags & 4) != 0:
        return True
    return any(
        tok in low
        for tok in ("times", "georgia", "garamond", "palatino", "minion", "caslon", "baskerville", "serif", "cambria", "tibo", "tiro")
    )


def _compute_rotation_deg(dir_vec: Any) -> float:
    """Compute counter-clockwise text rotation in degrees from PyMuPDF's y-downward dir=(dx, dy)."""
    if not dir_vec or len(dir_vec) != 2:
        return 0.0
    dx, dy = float(dir_vec[0]), float(dir_vec[1])
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return 0.0
    deg = math.degrees(math.atan2(-dy, dx))
    if abs(deg) < 0.15:
        return 0.0
    if abs(abs(deg) - 180.0) < 0.15:
        return 180.0
    return round(deg, 2)


def _vertical_overlap_ratio(a: BBoxPt, b: BBoxPt) -> float:
    ov = max(0.0, min(a.y1, b.y1) - max(a.y, b.y))
    denom = min(a.height, b.height)
    return (ov / denom) if denom > 0.0 else 0.0


def _union_bbox(a: BBoxPt, b: BBoxPt) -> BBoxPt:
    x0 = min(a.x, b.x)
    y0 = min(a.y, b.y)
    x1 = max(a.x1, b.x1)
    y1 = max(a.y1, b.y1)
    return BBoxPt(x=x0, y=y0, width=x1 - x0, height=y1 - y0)


def _intersection_area(a: BBoxPt, b: BBoxPt) -> float:
    ix0 = max(a.x, b.x)
    iy0 = max(a.y, b.y)
    ix1 = min(a.x1, b.x1)
    iy1 = min(a.y1, b.y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def _normalize_rawdict_blocks(raw_dict: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert PyMuPDF rawdict blocks into dict-compatible blocks with exact non-whitespace trimmed bboxes."""
    norm_blocks: list[dict[str, Any]] = []
    for blk in raw_dict.get("blocks", []):
        if blk.get("type", 0) != 0:
            norm_blocks.append(blk)
            continue
        norm_lines: list[dict[str, Any]] = []
        for ln in blk.get("lines", []):
            norm_spans: list[dict[str, Any]] = []
            for sp in ln.get("spans", []):
                chars = sp.get("chars")
                if isinstance(chars, list):
                    raw_text = "".join(str(ch.get("c", "")) for ch in chars)
                    nw_chars = [
                        ch
                        for ch in chars
                        if not str(ch.get("c", "")).isspace()
                        and isinstance(ch.get("bbox"), (list, tuple))
                        and len(ch["bbox"]) == 4
                    ]
                    if nw_chars:
                        trim_bbox = (
                            min(float(ch["bbox"][0]) for ch in nw_chars),
                            min(float(ch["bbox"][1]) for ch in nw_chars),
                            max(float(ch["bbox"][2]) for ch in nw_chars),
                            max(float(ch["bbox"][3]) for ch in nw_chars),
                        )
                    else:
                        trim_bbox = sp.get("bbox")
                else:
                    raw_text = str(sp.get("text", ""))
                    trim_bbox = sp.get("bbox")

                new_sp = dict(sp)
                new_sp["text"] = raw_text
                if trim_bbox is not None:
                    new_sp["bbox"] = trim_bbox
                norm_spans.append(new_sp)

            new_ln = dict(ln)
            new_ln["spans"] = norm_spans
            nw_span_boxes = [
                s["bbox"]
                for s in norm_spans
                if str(s.get("text", "")).strip() and s.get("bbox") and len(s["bbox"]) == 4
            ]
            if nw_span_boxes:
                new_ln["bbox"] = (
                    min(float(b[0]) for b in nw_span_boxes),
                    min(float(b[1]) for b in nw_span_boxes),
                    max(float(b[2]) for b in nw_span_boxes),
                    max(float(b[3]) for b in nw_span_boxes),
                )
            norm_lines.append(new_ln)
        new_blk = dict(blk)
        new_blk["lines"] = norm_lines
        norm_blocks.append(new_blk)
    return norm_blocks


def _collect_image_and_drawing_rects(page: fitz.Page) -> tuple[list[BBoxPt], list[BBoxPt]]:
    image_rects: list[BBoxPt] = []
    drawing_rects: list[BBoxPt] = []

    try:
        for info in page.get_image_info(xrefs=False):
            bb = info.get("bbox")
            if bb and len(bb) == 4:
                w = float(bb[2]) - float(bb[0])
                h = float(bb[3]) - float(bb[1])
                if w > 1.0 and h > 1.0:
                    image_rects.append(BBoxPt(x=float(bb[0]), y=float(bb[1]), width=w, height=h))
    except Exception:
        pass

    try:
        for d in page.get_drawings():
            r = d.get("rect")
            if r is not None and float(r.width) > 1.0 and float(r.height) > 1.0:
                drawing_rects.append(
                    BBoxPt(x=float(r.x0), y=float(r.y0), width=float(r.width), height=float(r.height))
                )
    except Exception:
        pass

    return image_rects, drawing_rects


def _classify_page_kind(page: fitz.Page, text_blocks: list[dict[str, Any]], image_rects: list[BBoxPt]) -> str:
    page_area = max(1.0, float(page.rect.width) * float(page.rect.height))
    char_count = 0
    for blk in text_blocks:
        if blk.get("type", 0) != 0:
            continue
        for ln in blk.get("lines", []):
            for sp in ln.get("spans", []):
                char_count += len(str(sp.get("text", "")).strip())

    max_img_ratio = max((ir.area() / page_area for ir in image_rects), default=0.0)
    total_img_ratio = min(1.0, sum(ir.area() for ir in image_rects) / page_area)

    if char_count == 0:
        if image_rects and (max_img_ratio >= 0.20 or total_img_ratio >= 0.25):
            return "SCAN"
        return "SCAN" if image_rects else "VECTOR"

    if max_img_ratio >= 0.25 or total_img_ratio >= 0.32:
        return "HYBRID"
    return "VECTOR"


def _sample_dark_bg_needs_halo(
    page_rgb: np.ndarray,
    bbox: BBoxPt,
    text_rgb: tuple[int, int, int],
    scale: float = 1.0,
) -> bool:
    """Return True if background around/under bbox has luminance < 95 while text color luminance > 180."""
    text_lum = _luminance(*text_rgb)
    if text_lum <= 180.0:
        return False

    h, w, _ = page_rgb.shape
    if h == 0 or w == 0:
        return False

    x0 = max(0, min(w - 1, int(math.floor(bbox.x * scale))))
    y0 = max(0, min(h - 1, int(math.floor(bbox.y * scale))))
    x1 = max(x0 + 1, min(w, int(math.ceil(bbox.x1 * scale))))
    y1 = max(y0 + 1, min(h, int(math.ceil(bbox.y1 * scale))))

    pad = max(2, int(round(3.0 * scale)))
    ox0 = max(0, x0 - pad)
    oy0 = max(0, y0 - pad)
    ox1 = min(w, x1 + pad)
    oy1 = min(h, y1 + pad)

    patch = page_rgb[oy0:oy1, ox0:ox1].astype(np.float32)
    if patch.size == 0:
        return False
    lum = 0.299 * patch[:, :, 0] + 0.587 * patch[:, :, 1] + 0.114 * patch[:, :, 2]
    # Use 30th percentile so bright foreground glyph strokes don't mask the dark background
    bg_lum = float(np.percentile(lum, 30))
    return bg_lum < 95.0


def _is_text_occluded_on_page(
    page_rgb: np.ndarray,
    bbox: BBoxPt,
    text_rgb: tuple[int, int, int],
    scale: float = 2.0,
    rotation_deg: float = 0.0,
) -> bool:
    """Return True if a text bbox is completely hidden beneath an opaque covering box in the rendered page."""
    h, w = page_rgb.shape[:2]
    if h == 0 or w == 0 or bbox.width <= 0.1 or bbox.height <= 0.1:
        return False

    # Inset slightly vertically on horizontal lines so adjacent lines' descenders/ascenders don't leak into the patch
    if abs(rotation_deg) <= 1.0:
        ins_y_top = min(1.8, bbox.height * 0.20) if bbox.height >= 4.0 else 0.0
        ins_y_bot = min(1.2, bbox.height * 0.14) if bbox.height >= 4.0 else 0.0
        ins_x = min(0.5, bbox.width * 0.10)
    else:
        ins_x = min(0.5, bbox.width * 0.10)
        ins_y_top = min(0.5, bbox.height * 0.10)
        ins_y_bot = min(0.5, bbox.height * 0.10)

    x0 = max(0, min(w - 2, int(round((bbox.x + ins_x) * scale))))
    x1 = max(x0 + 2, min(w, int(round((bbox.x1 - ins_x) * scale))))
    y0 = max(0, min(h - 2, int(round((bbox.y + ins_y_top) * scale))))
    y1 = max(y0 + 2, min(h, int(round((bbox.y1 - ins_y_bot) * scale))))

    patch = page_rgb[y0:y1, x0:x1]
    if patch.size == 0:
        return False

    flat = patch.reshape(-1, 3).astype(np.float32)
    if float(np.std(flat)) < 3.2 and float(np.max(np.ptp(flat, axis=0))) < 12.0:
        patch_median = np.median(flat, axis=0)
        color_dist = float(np.linalg.norm(patch_median - np.array(text_rgb, dtype=np.float32)))
        if color_dist > 35.0:
            return True
    return False


def _clamp_bbox_to_page(box: BBoxPt, page_w: float, page_h: float) -> BBoxPt | None:
    x0 = max(0.0, min(page_w, box.x))
    y0 = max(0.0, min(page_h, box.y))
    x1 = max(0.0, min(page_w, box.x1))
    y1 = max(0.0, min(page_h, box.y1))
    if x1 <= x0 + 0.1 or y1 <= y0 + 0.1:
        return None
    return BBoxPt(x=round(x0, 2), y=round(y0, 2), width=round(x1 - x0, 2), height=round(y1 - y0, 2))


def _deduplicate_boxes(boxes: list[BBoxPt], tolerance: float = 2.5) -> list[BBoxPt]:
    if len(boxes) <= 1:
        return list(boxes)
    ordered = sorted(boxes, key=lambda b: b.area(), reverse=True)
    kept: list[BBoxPt] = []
    for cand in ordered:
        if any(existing.contains(cand, tolerance=tolerance) for existing in kept):
            continue
        kept.append(cand)
    kept.sort(key=lambda b: (b.y, b.x))
    return kept


def _collect_graphic_obstacles_and_borders(
    page: fitz.Page,
    t_blocks: list[dict[str, Any]],
    mockup_zones: list[BBoxPt],
    page_rgb: np.ndarray | None = None,
    page_rgb_scale: float = 2.0,
) -> tuple[list[BBoxPt], list[BBoxPt]]:
    """Collect non-text graphic obstacles (icons, art, arrows, mockups) and vector border/table line segments."""
    page_w = float(page.rect.width)
    page_h = float(page.rect.height)
    page_area = max(1.0, page_w * page_h)

    # Gather trimmed non-whitespace original line rects (skipping hidden/mockup/microscopic text)
    orig_line_rects: list[BBoxPt] = []
    for blk in t_blocks:
        if blk.get("type", 0) != 0:
            continue
        for ln in blk.get("lines", []):
            nw_spans = [
                sp
                for sp in ln.get("spans", [])
                if str(sp.get("text", "")).strip() and sp.get("bbox") and len(sp["bbox"]) == 4
            ]
            if not nw_spans:
                continue
            dom = max(nw_spans, key=lambda s: len(str(s.get("text", "")).strip()))
            if float(dom.get("size", 10.0)) < 5.0:
                continue
            x0 = min(float(s["bbox"][0]) for s in nw_spans)
            y0 = min(float(s["bbox"][1]) for s in nw_spans)
            x1 = max(float(s["bbox"][2]) for s in nw_spans)
            y1 = max(float(s["bbox"][3]) for s in nw_spans)
            l_bbox = BBoxPt(x=x0, y=y0, width=max(0.5, x1 - x0), height=max(0.5, y1 - y0))
            if is_inside_mockup_zone(l_bbox, mockup_zones):
                continue
            if page_rgb is not None:
                c_rgb = _color_int_to_rgb(int(dom.get("color", 0)))
                rot_deg = _compute_rotation_deg(ln.get("dir"))
                if _is_text_occluded_on_page(page_rgb, l_bbox, c_rgb, scale=page_rgb_scale, rotation_deg=rot_deg):
                    continue
            orig_line_rects.append(l_bbox)

    # 1. Raster graphic obstacles (prefer real xref > 0 XObjects; skip shadow wrappers and text-box backgrounds)
    real_img_boxes: list[BBoxPt] = []
    shadow_img_boxes: list[BBoxPt] = []
    try:
        for info in page.get_image_info(xrefs=True):
            bb = info.get("bbox")
            if not bb or len(bb) != 4:
                continue
            raw_box = BBoxPt(
                x=float(bb[0]),
                y=float(bb[1]),
                width=float(bb[2]) - float(bb[0]),
                height=float(bb[3]) - float(bb[1]),
            )
            clamped = _clamp_bbox_to_page(raw_box, page_w, page_h)
            if clamped is None:
                continue
            if clamped.width < 8.0 or clamped.height < 8.0:
                continue
            area = clamped.area()
            if area < 64.0 or area >= 0.42 * page_area:
                continue
            if int(info.get("xref", 0)) > 0:
                real_img_boxes.append(clamped)
            else:
                shadow_img_boxes.append(clamped)
    except Exception:
        pass

    raster_obstacles: list[BBoxPt] = []
    for box in real_img_boxes:
        inside_lines = sum(
            1 for lr in orig_line_rects if lr.area() > 0.0 and _intersection_area(lr, box) > 0.45 * lr.area()
        )
        if inside_lines >= 2:
            continue
        raster_obstacles.append(box)

    for sh in shadow_img_boxes:
        if any(sh.contains(rb, tolerance=3.0) for rb in real_img_boxes):
            continue
        if any(sh.contains(mz, tolerance=3.0) for mz in mockup_zones):
            continue
        # Drop-shadow layers that sit behind text callouts/badges must not become obstacles
        has_text_inside = any(
            lr.area() > 0.0 and _intersection_area(lr, sh) > 0.25 * lr.area() for lr in orig_line_rects
        )
        if has_text_inside:
            continue
        raster_obstacles.append(sh)

    # 2. Vector border_segments and solid vector graphic_obstacles (arrows, shapes, small icons)
    border_segments: list[BBoxPt] = []
    raw_vec_obstacles: list[BBoxPt] = []
    try:
        for d in page.get_drawings():
            r = d.get("rect")
            if r is None:
                continue
            x0, y0, x1, y1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
            w = x1 - x0
            h = y1 - y0
            area = max(0.0, w) * max(0.0, h)
            has_stroke = d.get("color") is not None
            fill = d.get("fill")
            has_fill = fill is not None

            # Thin vertical or horizontal rules/dividers -> border_segments
            if w <= 3.5 and h >= 14.0:
                seg = _clamp_bbox_to_page(BBoxPt(x=x0, y=y0, width=max(1.0, w), height=h), page_w, page_h)
                if seg is not None:
                    border_segments.append(seg)
                continue
            if h <= 3.5 and w >= 20.0:
                seg = _clamp_bbox_to_page(BBoxPt(x=x0, y=y0, width=w, height=max(1.0, h)), page_w, page_h)
                if seg is not None:
                    border_segments.append(seg)
                continue

            # Stroked frames/cells -> decompose into 4 edge border_segments
            if has_stroke and w >= 25.0 and h >= 14.0 and area < 0.70 * page_area:
                for edge in (
                    BBoxPt(x=x0, y=y0, width=1.5, height=h),
                    BBoxPt(x=x1 - 1.5, y=y0, width=1.5, height=h),
                    BBoxPt(x=x0, y=y0, width=w, height=1.5),
                    BBoxPt(x=x0, y=y1 - 1.5, width=w, height=1.5),
                ):
                    c_edge = _clamp_bbox_to_page(edge, page_w, page_h)
                    if c_edge is not None:
                        border_segments.append(c_edge)

            # Compact vector art / arrows / solid badges -> candidate vector graphic obstacles
            if w > 3.5 and h > 3.5 and w <= 120.0 and h <= 120.0 and area >= 50.0:
                is_arrow_stroke = has_stroke and not has_fill and w <= 70.0 and h <= 35.0
                if has_fill or is_arrow_stroke:
                    cand = _clamp_bbox_to_page(BBoxPt(x=x0, y=y0, width=w, height=h), page_w, page_h)
                    if cand is None:
                        continue
                    # Ignore pure black drop-shadow rects wrapping an already-captured raster image
                    is_black_shadow = (
                        has_fill
                        and not has_stroke
                        and isinstance(fill, (list, tuple))
                        and len(fill) >= 3
                        and max(float(v) for v in fill[:3]) <= 0.05
                    )
                    if is_black_shadow and any(
                        cand.contains(rb, tolerance=3.0) and rb.area() >= 0.50 * cand.area()
                        for rb in real_img_boxes
                    ):
                        continue
                    raw_vec_obstacles.append(cand)
    except Exception:
        pass

    # Merge overlapping compact vector shapes (e.g. arrow shaft + arrowhead) up to 120x120pt
    merged_vec = list(raw_vec_obstacles)
    changed = True
    while changed and len(merged_vec) > 1:
        changed = False
        next_vec: list[BBoxPt] = []
        used = [False] * len(merged_vec)
        for i in range(len(merged_vec)):
            if used[i]:
                continue
            cur = merged_vec[i]
            for j in range(i + 1, len(merged_vec)):
                if used[j]:
                    continue
                if cur.intersects(merged_vec[j], padding=1.5):
                    u = _union_bbox(cur, merged_vec[j])
                    if u.width <= 120.0 and u.height <= 120.0:
                        cur = u
                        used[j] = True
                        changed = True
            next_vec.append(cur)
        merged_vec = next_vec

    vector_obstacles: list[BBoxPt] = []
    for vbox in merged_vec:
        if vbox.area() < 50.0:
            continue
        contains_text = any(
            lr.area() > 0.0 and _intersection_area(lr, vbox) > 0.35 * lr.area() for lr in orig_line_rects
        )
        if contains_text:
            continue
        vector_obstacles.append(vbox)

    # Deduplicate border_segments (near-identical edges from adjacent table cells)
    dedup_borders: list[BBoxPt] = []
    seen_border_keys: set[tuple[int, int, int, int]] = set()
    for seg in border_segments:
        key = (
            int(round(seg.x)),
            int(round(seg.y)),
            int(round(seg.x1)),
            int(round(seg.y1)),
        )
        if key not in seen_border_keys:
            seen_border_keys.add(key)
            dedup_borders.append(seg)
    dedup_borders.sort(key=lambda b: (b.y, b.x))

    all_obstacles = _deduplicate_boxes(list(mockup_zones) + raster_obstacles + vector_obstacles, tolerance=2.5)
    return all_obstacles, dedup_borders


def _try_ocr_scan_page(
    page: fitz.Page,
    page_num: int,
    mockup_zones: list[BBoxPt],
    page_rgb: np.ndarray,
    page_rgb_scale: float = 2.0,
) -> list[dict[str, Any]]:
    """Optional RapidOCR fallback for SCAN pages with 0 vector text blocks. Degrades cleanly if uninstalled."""
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]
    except ImportError:
        return []

    try:
        ocr = RapidOCR()
        scale = 2.0
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        results, _ = ocr(img)
        if not results:
            return []
        extracted: list[dict[str, Any]] = []
        for item in results:
            if len(item) < 3:
                continue
            quad, text, conf = item[0], str(item[1]).strip(), float(item[2])
            if not text or conf < 0.45:
                continue
            xs = [float(pt[0]) / scale for pt in quad]
            ys = [float(pt[1]) / scale for pt in quad]
            bbox = BBoxPt(x=min(xs), y=min(ys), width=max(1.0, max(xs) - min(xs)), height=max(1.0, max(ys) - min(ys)))
            if is_inside_mockup_zone(bbox, mockup_zones):
                continue
            est_font_size = round(max(6.5, bbox.height * 0.78), 2)
            # Estimate foreground color from darkest vs brightest extremes in bbox
            needs_halo = _sample_dark_bg_needs_halo(page_rgb, bbox, (255, 255, 255), scale=page_rgb_scale)
            color_hex = "#FFFFFF" if needs_halo else "#1A1A1A"
            extracted.append(
                {
                    "bbox": bbox,
                    "text": text,
                    "font_name": "Helvetica",
                    "font_size_pt": est_font_size,
                    "color_hex": color_hex,
                    "text_rgb": (255, 255, 255) if needs_halo else (26, 26, 26),
                    "is_bold": False,
                    "is_italic": False,
                    "is_serif": False,
                    "alignment": "left",
                    "rotation_deg": 0.0,
                    "needs_stroke_halo": needs_halo,
                    "inline_icons": [],
                    "flow_bands": [],
                    "orig_line_rects": [bbox],
                    "toc_structure": None,
                }
            )
        return extracted
    except Exception:
        return []


def _is_title_cased_noun_phrase(text: str) -> bool:
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 48:
        return False
    if cleaned[-1] in ".:;?!":
        return False
    if cleaned.lower() in NON_CARD_RULE_HEADERS:
        return False
    if "[" in cleaned or "]" in cleaned:
        return False
    words = cleaned.split()
    if not (1 <= len(words) <= 4):
        return False
    cap_words = 0
    for idx, word in enumerate(words):
        stripped_word = word.strip("()'\"“”")
        if not stripped_word:
            return False
        if idx > 0 and stripped_word.lower() in TITLE_SMALL_WORDS:
            continue
        # Support hyphenated names like "White-backed" or "Man-at-Arms"
        first_part = stripped_word.split("-")[0]
        if not first_part or not first_part[0].isupper():
            return False
        if not any(ch.isalpha() for ch in first_part):
            return False
        cap_words += 1
    return cap_words >= 1


def _collect_line_nw_chars(
    spans: list[dict[str, Any]],
) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Collect all non-whitespace (char, bbox) tuples from rawdict spans in left-to-right order."""
    out: list[tuple[str, tuple[float, float, float, float]]] = []
    for sp in spans:
        for ch in sp.get("chars", []):
            c = str(ch.get("c", ""))
            bb = ch.get("bbox")
            if c and not c.isspace() and isinstance(bb, (list, tuple)) and len(bb) == 4:
                out.append((c, (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))))
    out.sort(key=lambda item: item[1][0])
    return out


def _assemble_toc_rows(enriched_lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Assemble multi-fragment TOC / dot-leader rows (prefix + label/dots + page number) and attach toc_structure."""
    n = len(enriched_lines)
    if n == 0:
        return []

    consumed: set[int] = set()
    assembled: dict[int, dict[str, Any]] = {}

    for i, ml in enumerate(enriched_lines):
        if i in consumed or abs(ml["rotation_deg"]) > 1.0:
            continue
        txt = ml["text"].strip()
        if not DOT_LEADER_RUN_RE.search(txt):
            continue

        m_with_page = TOC_TRAILING_PAGE_RE.match(txt)
        m_dots_only = None if m_with_page else TOC_TRAILING_DOTS_RE.match(txt)
        if not m_with_page and not m_dots_only:
            continue

        if m_with_page:
            raw_left = m_with_page.group(1).strip()
            dots_raw = m_with_page.group(2)
            page_num = m_with_page.group(3).strip()
            right_idx: int | None = None
        else:
            assert m_dots_only is not None
            raw_left = m_dots_only.group(1).strip()
            dots_raw = m_dots_only.group(2)
            # Search for the nearest unobstructed page-number fragment to the right on the same row
            best_r_idx: int | None = None
            best_r_gap = 1e9
            for j, cand in enumerate(enriched_lines):
                if j == i or j in consumed or abs(cand["rotation_deg"]) > 1.0:
                    continue
                if _vertical_overlap_ratio(ml["bbox"], cand["bbox"]) < 0.65:
                    continue
                if abs(cand["font_size_pt"] - ml["font_size_pt"]) > 2.5:
                    continue
                gap = cand["bbox"].x - ml["bbox"].x1
                if -2.0 <= gap <= 95.0 and TOC_PAGE_NUM_RE.fullmatch(cand["text"].strip()):
                    blocked = any(
                        k not in (i, j)
                        and k not in consumed
                        and _vertical_overlap_ratio(ml["bbox"], other["bbox"]) >= 0.55
                        and other["bbox"].x >= ml["bbox"].x1 - 1.0
                        and other["bbox"].x1 <= cand["bbox"].x + 1.0
                        for k, other in enumerate(enriched_lines)
                    )
                    if not blocked and gap < best_r_gap:
                        best_r_gap = gap
                        best_r_idx = j
            if best_r_idx is None:
                continue
            right_idx = best_r_idx
            page_num = enriched_lines[right_idx]["text"].strip()

        # Strip any residual trailing dot-run stuck onto raw_left (e.g. "DEFCON Status... .......")
        raw_left_clean = re.sub(r"\.{2,}$", "", raw_left).strip()
        if not any(ch.isalnum() for ch in raw_left_clean):
            continue

        dot_style = "spaced" if ". ." in dots_raw else "tight"
        nw_chars = _collect_line_nw_chars(ml["spans"])

        # Resolve inline prefix vs separate left prefix fragment
        prefix = ""
        prefix_x: float | None = None
        label_x = float(ml["bbox"].x)
        label = raw_left_clean
        left_idx: int | None = None

        m_inline_pref = TOC_INLINE_PREFIX_RE.match(raw_left_clean)
        if m_inline_pref:
            prefix = m_inline_pref.group(1).strip()
            label = m_inline_pref.group(2).strip()
            prefix_x = float(ml["bbox"].x)
            pref_nw = "".join(ch for ch in prefix if not ch.isspace())
            if nw_chars and len(nw_chars) > len(pref_nw):
                prefix_x = nw_chars[0][1][0]
                label_x = nw_chars[len(pref_nw)][1][0]
            else:
                nw_spans = [s for s in ml["spans"] if str(s.get("text", "")).strip()]
                if len(nw_spans) >= 2 and str(nw_spans[0].get("text", "")).strip() == prefix:
                    label_x = float(nw_spans[1]["bbox"][0])
                else:
                    label_x = float(ml["bbox"].x) + (len(prefix) + 1) * ml["font_size_pt"] * 0.55
        else:
            best_l_idx: int | None = None
            best_l_gap = 1e9
            for j, cand in enumerate(enriched_lines):
                if j == i or j == right_idx or j in consumed or abs(cand["rotation_deg"]) > 1.0:
                    continue
                if _vertical_overlap_ratio(ml["bbox"], cand["bbox"]) < 0.65:
                    continue
                if abs(cand["font_size_pt"] - ml["font_size_pt"]) > 2.5:
                    continue
                gap = ml["bbox"].x - cand["bbox"].x1
                if -2.0 <= gap <= 35.0 and TOC_PREFIX_RE.fullmatch(cand["text"].strip()):
                    if gap < best_l_gap:
                        best_l_gap = gap
                        best_l_idx = j
            if best_l_idx is not None:
                left_idx = best_l_idx
                prefix = enriched_lines[left_idx]["text"].strip()
                prefix_x = float(enriched_lines[left_idx]["bbox"].x)
                label_x = float(ml["bbox"].x)

        if not any(ch.isalnum() for ch in label):
            continue

        # Resolve dots_x1, page_x, page_x1
        if right_idx is not None:
            r_box = enriched_lines[right_idx]["bbox"]
            dots_x1 = float(ml["bbox"].x1)
            page_x = float(r_box.x)
            page_x1 = float(r_box.x1)
        else:
            page_nw = "".join(ch for ch in page_num if not ch.isspace())
            if nw_chars and len(nw_chars) > len(page_nw) and "".join(c for c, _ in nw_chars[-len(page_nw) :]) == page_nw:
                page_x = nw_chars[-len(page_nw)][1][0]
                page_x1 = nw_chars[-1][1][2]
                dots_x1 = nw_chars[-len(page_nw) - 1][1][2]
            else:
                page_x1 = float(ml["bbox"].x1)
                page_x = max(float(ml["bbox"].x), page_x1 - len(page_num) * ml["font_size_pt"] * 0.55)
                dots_x1 = max(float(ml["bbox"].x), page_x - ml["font_size_pt"] * 0.4)

        merged_box = ml["bbox"]
        merged_spans = list(ml["spans"])
        merged_icons = list(ml["inline_icons"])
        if left_idx is not None:
            consumed.add(left_idx)
            merged_box = _union_bbox(enriched_lines[left_idx]["bbox"], merged_box)
            merged_spans = list(enriched_lines[left_idx]["spans"]) + merged_spans
            merged_icons = list(enriched_lines[left_idx]["inline_icons"]) + merged_icons
        if right_idx is not None:
            consumed.add(right_idx)
            merged_box = _union_bbox(merged_box, enriched_lines[right_idx]["bbox"])
            merged_spans = merged_spans + list(enriched_lines[right_idx]["spans"])
            merged_icons = merged_icons + list(enriched_lines[right_idx]["inline_icons"])

        dots_norm = ". . . ." if dot_style == "spaced" else "...."
        norm_text = f"{prefix} {label} {dots_norm} {page_num}" if prefix else f"{label} {dots_norm} {page_num}"

        row_item = dict(ml)
        row_item["bbox"] = merged_box
        row_item["spans"] = merged_spans
        row_item["inline_icons"] = merged_icons
        row_item["text"] = norm_text
        row_item["toc_structure"] = {
            "prefix": prefix,
            "prefix_x": round(prefix_x, 2) if prefix_x is not None else None,
            "label_x": round(label_x, 2),
            "dots_x1": round(dots_x1, 2),
            "page_num": page_num,
            "page_x": round(page_x, 2),
            "page_x1": round(page_x1, 2),
            "dot_style": dot_style,
        }
        assembled[i] = row_item

    # Normalize right-edge page_x1 within each TOC column so 1-digit and 2-digit page numbers align flush-right
    toc_cols: list[list[dict[str, Any]]] = []
    for row_item in sorted(assembled.values(), key=lambda r: float(r["bbox"].x)):
        ts = row_item.get("toc_structure")
        if not isinstance(ts, dict):
            continue
        placed_col = False
        for col in toc_cols:
            ref_ts = col[0]["toc_structure"]
            if (
                abs(float(row_item["bbox"].x) - float(col[0]["bbox"].x)) <= 50.0
                and abs(float(ts["dots_x1"]) - float(ref_ts["dots_x1"])) <= 35.0
            ):
                col.append(row_item)
                placed_col = True
                break
        if not placed_col:
            toc_cols.append([row_item])

    for col in toc_cols:
        if len(col) >= 2:
            col_max_px1 = round(max(float(r["toc_structure"]["page_x1"]) for r in col), 2)
            for r in col:
                r["toc_structure"]["page_x1"] = col_max_px1
                new_w = max(r["bbox"].width, col_max_px1 - r["bbox"].x)
                r["bbox"] = BBoxPt(x=r["bbox"].x, y=r["bbox"].y, width=new_w, height=r["bbox"].height)

    out: list[dict[str, Any]] = []
    for idx in range(n):
        if idx in consumed:
            continue
        out.append(assembled.get(idx, enriched_lines[idx]))
    return out


def _compute_flow_bands(
    lines: list[dict[str, Any]],
    graphic_obstacles: list[BBoxPt],
    alignment: str,
) -> list[BBoxPt]:
    """Build non-rectangular horizontal flow bands when a block wraps around a left/right graphic obstacle."""
    if len(lines) < 2 or alignment == "center" or abs(lines[0]["rotation_deg"]) > 1.0:
        return []

    block_max_x1 = max(l["bbox"].x1 for l in lines)

    # Compute per-line effective right boundary clipped by any graphic_obstacle on the right
    line_right_caps: list[float] = []
    for ln in lines:
        lb: BBoxPt = ln["bbox"]
        right_obs = [
            obs
            for obs in graphic_obstacles
            if (min(lb.y1, obs.y1) - max(lb.y, obs.y) > 1.5)
            and obs.x >= lb.x1 - 4.0
            and obs.x < block_max_x1 - 6.0
        ]
        if right_obs:
            min_obs_x = min(o.x for o in right_obs)
            line_right_caps.append(max(lb.x1, min(block_max_x1, min_obs_x - 3.0)))
        else:
            line_right_caps.append(block_max_x1)

    band_groups: list[list[dict[str, Any]]] = [[lines[0]]]
    band_x0 = lines[0].get("text_bbox", lines[0]["bbox"]).x
    band_cap = line_right_caps[0]

    for idx in range(1, len(lines)):
        ln = lines[idx]
        cur_x0 = ln.get("text_bbox", ln["bbox"]).x
        cur_cap = line_right_caps[idx]
        if abs(cur_x0 - band_x0) >= 12.0 or abs(cur_cap - band_cap) >= 16.0:
            band_groups.append([ln])
            band_x0 = cur_x0
            band_cap = cur_cap
        else:
            band_groups[-1].append(ln)

    if len(band_groups) < 2:
        return []

    bands: list[BBoxPt] = []
    for b_lines in band_groups:
        bx0 = min(l.get("text_bbox", l["bbox"]).x for l in b_lines)
        by0 = min(l.get("text_bbox", l["bbox"]).y for l in b_lines)
        by1 = max(l.get("text_bbox", l["bbox"]).y1 for l in b_lines)
        band_raw_x1 = max(l.get("text_bbox", l["bbox"]).x1 for l in b_lines)

        right_obs = [
            obs
            for obs in graphic_obstacles
            if (min(by1, obs.y1) - max(by0, obs.y) > 1.5)
            and obs.x >= band_raw_x1 - 4.0
            and obs.x < block_max_x1 - 6.0
        ]
        if right_obs:
            bx1 = max(band_raw_x1, min(block_max_x1, min(o.x for o in right_obs) - 3.0))
        else:
            bx1 = block_max_x1

        bands.append(
            BBoxPt(
                x=round(bx0, 2),
                y=round(by0, 2),
                width=round(max(1.0, bx1 - bx0), 2),
                height=round(max(1.0, by1 - by0), 2),
            )
        )

    left_diff = max(b.x for b in bands) - min(b.x for b in bands)
    right_diff = max(b.x1 for b in bands) - min(b.x1 for b in bands)
    if left_diff < 10.0 and right_diff < 10.0:
        return []

    # Avoid emitting flow_bands for a trivial 1-line paragraph first-line indent with no obstacle in the notch
    if len(bands) == 2 and len(band_groups[0]) == 1 and right_diff < 10.0 and left_diff < 22.0:
        notch_x0 = min(bands[0].x, bands[1].x) - 4.0
        notch_x1 = max(bands[0].x, bands[1].x) + 4.0
        notch = BBoxPt(
            x=notch_x0,
            y=bands[0].y - 4.0,
            width=max(1.0, notch_x1 - notch_x0),
            height=bands[0].height + 8.0,
        )
        if not any(obs.intersects(notch) and _intersection_area(obs, notch) >= 25.0 for obs in graphic_obstacles):
            return []

    return bands


def _is_stacked_centered_item_list(lines: list[dict[str, Any]], alignment: str) -> bool:
    """Return True when a centered multi-line block is a stacked component/credits item list needing '\\n' joins."""
    if alignment != "center" or len(lines) < 2:
        return False
    txts = [l["text"].strip() for l in lines if l["text"].strip()]
    if len(txts) < 2:
        return False

    half_threshold = math.ceil(len(txts) * 0.5)
    # 1. >= 50% of lines end with "(count)" or ":" (e.g. "Containing:", "Dagger (2)", "Diplomacy (1)")
    if sum(1 for t in txts if PAREN_COUNT_END_RE.search(t) or t.endswith(":")) >= half_threshold:
        return True
    # 2. >= 50% of lines start with quantity + label (e.g. "4 Conflict I", "4 large (worth 5)", "8 Arrakis Liaison")
    if sum(1 for t in txts if ITEM_QTY_START_RE.match(t)) >= half_threshold:
        return True
    # 3. Short stacked title/credit lines (<= 32 chars avg, no sentence-ending punctuation, no lowercase continuation)
    avg_len = sum(len(t) for t in txts) / len(txts)
    if (
        avg_len <= 32.0
        and lines[0]["font_size_pt"] <= 14.0
        and not any(t[-1] in ".!?;" for t in txts)
        and not any(t[0].islower() for t in txts[1:])
    ):
        return True
    return False


def _extract_page_logical_blocks(
    page: fitz.Page,
    page_num: int,
    text_blocks: list[dict[str, Any]],
    mockup_zones: list[BBoxPt],
    assets_dir: Path,
    page_rgb: np.ndarray,
    image_rects: list[BBoxPt] | None = None,
    graphic_obstacles: list[BBoxPt] | None = None,
    page_rgb_scale: float = 2.0,
    border_segments: list[BBoxPt] | None = None,
) -> list[dict[str, Any]]:
    """Extract, icon-splice, and group text lines into clean logical blocks outside mockup zones."""
    all_small_graphics = [
        g for g in collect_page_small_graphics(page) if not is_inside_mockup_zone(g, mockup_zones)
    ]

    effective_obstacles: list[BBoxPt] = list(graphic_obstacles) if graphic_obstacles is not None else list(mockup_zones)
    if graphic_obstacles is None and image_rects:
        for ir in image_rects:
            if 600.0 <= ir.area() < 4000.0 and not any(mz.contains(ir, tolerance=4.0) for mz in mockup_zones):
                effective_obstacles.append(ir)
    non_mockup_obstacles = [
        obs for obs in effective_obstacles if not any(mz.contains(obs, tolerance=3.0) for mz in mockup_zones)
    ]

    # Step 1: Collect raw lines outside protected mockup zones & filter occluded/invisible text
    raw_lines: list[dict[str, Any]] = []
    for b_idx, blk in enumerate(text_blocks):
        if blk.get("type", 0) != 0:
            continue
        for ln in blk.get("lines", []):
            kept_spans: list[dict[str, Any]] = []
            for sp in ln.get("spans", []):
                if DECORATIVE_DINGBAT_FONT_RE.search(str(sp.get("font", ""))):
                    continue
                sb = sp.get("bbox")
                if not sb or len(sb) != 4:
                    continue
                sp_bbox = BBoxPt(
                    x=float(sb[0]),
                    y=float(sb[1]),
                    width=max(0.1, float(sb[2]) - float(sb[0])),
                    height=max(0.1, float(sb[3]) - float(sb[1])),
                )
                if is_inside_mockup_zone(sp_bbox, mockup_zones):
                    continue
                kept_spans.append(sp)

            # Trim leading/trailing whitespace-only spans so line/span bounds never include empty gutter spaces
            while kept_spans and not str(kept_spans[0].get("text", "")).strip():
                kept_spans.pop(0)
            while kept_spans and not str(kept_spans[-1].get("text", "")).strip():
                kept_spans.pop()

            non_ws_spans = [s for s in kept_spans if str(s.get("text", "")).strip()]
            if not non_ws_spans:
                continue

            x0 = min(float(s["bbox"][0]) for s in non_ws_spans)
            y0 = min(float(s["bbox"][1]) for s in non_ws_spans)
            x1 = max(float(s["bbox"][2]) for s in non_ws_spans)
            y1 = max(float(s["bbox"][3]) for s in non_ws_spans)
            l_bbox = BBoxPt(x=x0, y=y0, width=max(0.5, x1 - x0), height=max(0.5, y1 - y0))
            if is_inside_mockup_zone(l_bbox, mockup_zones):
                continue

            # Dominant span determines font style; for "Lead-in: body text" mixed lines, prefer the body continuation
            # span so line 1 stays at body size/color and merges naturally with continuation lines below.
            dom = max(non_ws_spans, key=lambda s: len(str(s.get("text", "")).strip()))
            if len(non_ws_spans) >= 2:
                first_txt = str(non_ws_spans[0].get("text", "")).strip()
                first_size = float(non_ws_spans[0].get("size", 10.0))
                if first_txt.endswith(":") or (":" in first_txt and len(first_txt) <= 40):
                    body_tail = [
                        s
                        for s in non_ws_spans[1:]
                        if len(str(s.get("text", "")).strip()) >= 4
                        and (
                            float(s.get("size", 10.0)) <= first_size - 0.8
                            or int(s.get("color", 0)) != int(non_ws_spans[0].get("color", 0))
                        )
                    ]
                    if body_tail:
                        dom = max(body_tail, key=lambda s: len(str(s.get("text", "")).strip()))
            f_name = str(dom.get("font", "Helvetica"))
            f_size = float(dom.get("size", 10.0))
            if f_size < 5.0:
                # Skip microscopic miniature card/board thumbnail labels (< 5pt) in setup diagrams
                continue
            f_flags = int(dom.get("flags", 0))
            c_rgb = _color_int_to_rgb(int(dom.get("color", 0)))
            rot_deg = _compute_rotation_deg(ln.get("dir"))

            if _is_text_occluded_on_page(page_rgb, l_bbox, c_rgb, scale=page_rgb_scale, rotation_deg=rot_deg):
                continue

            raw_lines.append(
                {
                    "orig_block": b_idx,
                    "bbox": l_bbox,
                    "spans": kept_spans,
                    "font_name": f_name,
                    "font_size_pt": f_size,
                    "flags": f_flags,
                    "is_bold": _is_bold_span(f_name, f_flags),
                    "is_italic": _is_italic_span(f_name, f_flags),
                    "is_serif": _is_serif_font(f_name, f_flags),
                    "text_rgb": c_rgb,
                    "color_hex": _rgb_to_hex(*c_rgb),
                    "rotation_deg": rot_deg,
                }
            )

    if not raw_lines:
        return []

    page_width = float(page.rect.width)
    column_gutters = _detect_column_gutters(raw_lines, page_width)

    # Step 2: Merge collinear horizontal line fragments bridged by an inline icon or tiny kerning gap
    # (never merging across a detected vertical column gutter!)
    raw_lines.sort(key=lambda r: (round(r["bbox"].y, 1), r["bbox"].x))
    merged_lines: list[dict[str, Any]] = []
    used_line = [False] * len(raw_lines)

    for i in range(len(raw_lines)):
        if used_line[i]:
            continue
        cur = dict(raw_lines[i])
        cur["spans"] = list(raw_lines[i]["spans"])

        if abs(cur["rotation_deg"]) <= 1.0:
            extended = True
            while extended:
                extended = False
                for j in range(i + 1, len(raw_lines)):
                    if used_line[j]:
                        continue
                    nxt = raw_lines[j]
                    if abs(nxt["rotation_deg"]) > 1.0:
                        continue
                    if _vertical_overlap_ratio(cur["bbox"], nxt["bbox"]) < 0.68:
                        continue
                    if abs(cur["font_size_pt"] - nxt["font_size_pt"]) > 1.8:
                        continue
                    gap = nxt["bbox"].x - cur["bbox"].x1
                    if gap < -3.0:
                        continue
                    if column_gutters and _crosses_gutter(cur["bbox"].x1, nxt["bbox"].x, column_gutters):
                        continue
                    tiny_kerning_gap = gap <= max(cur["font_size_pt"], nxt["font_size_pt"]) * 0.55 and (
                        cur["is_bold"] == nxt["is_bold"]
                    )
                    icon_bridged = False
                    if not tiny_kerning_gap and gap <= 60.0:
                        for g in all_small_graphics:
                            if (
                                _vertical_overlap_ratio(g, cur["bbox"]) >= 0.5
                                and g.x >= cur["bbox"].x1 - 4.0
                                and g.x1 <= nxt["bbox"].x + 4.0
                            ):
                                icon_bridged = True
                                break
                    if tiny_kerning_gap or icon_bridged:
                        cur["spans"].extend(nxt["spans"])
                        cur["bbox"] = _union_bbox(cur["bbox"], nxt["bbox"])
                        used_line[j] = True
                        extended = True
        merged_lines.append(cur)

    # Step 3: Run inline icon detection on each logical line (preventing duplicate claims & cross-gutter claims)
    icon_counter = 1
    claimed_graphic_ids: set[int] = set()
    enriched_lines: list[dict[str, Any]] = []

    def _col_for_bbox(bb: BBoxPt) -> int:
        if not column_gutters:
            return 0
        for g0, g1 in column_gutters:
            if bb.x < g0 - 8.0 and bb.x1 > g1 + 8.0:
                return -1
        return _column_index_for_x(bb.x + bb.width * 0.5, column_gutters)

    for ml in merged_lines:
        ml_col = _col_for_bbox(ml["bbox"])
        available_graphics = [
            g
            for idx_g, g in enumerate(all_small_graphics)
            if idx_g not in claimed_graphic_ids
            and (
                not column_gutters
                or ml_col == -1
                or _column_index_for_x(g.x + g.width * 0.5, column_gutters) == ml_col
            )
        ]
        line_text, line_icons = detect_and_extract_inline_icons(
            page=page,
            line_bbox=ml["bbox"],
            spans=ml["spans"],
            assets_dir=assets_dir,
            page_num=page_num,
            icon_counter_start=icon_counter,
            candidate_graphics=available_graphics,
        )
        line_text_clean = re.sub(r" {2,}", " ", line_text).strip()
        if not line_text_clean:
            continue

        # Preserve pure text bbox before expanding with tall inline icons so vertical pitch & line-to-line
        # grouping never get distorted by 20-26pt leading callout badges.
        ml["text_bbox"] = ml["bbox"]
        ml["col_idx"] = ml_col

        if line_icons:
            icon_counter += len(line_icons)
            line_union = ml["bbox"]
            for ic in line_icons:
                line_union = _union_bbox(line_union, ic.orig_bbox_pt)
                for idx_g, g in enumerate(all_small_graphics):
                    if g.intersects(ic.orig_bbox_pt, padding=0.5):
                        claimed_graphic_ids.add(idx_g)
            ml["bbox"] = line_union

        ml["text"] = line_text_clean
        ml["inline_icons"] = line_icons
        ml["toc_structure"] = None
        enriched_lines.append(ml)

    if not enriched_lines:
        return []

    # Step 3.5: Assemble multi-column TOC / dot-leader rows (prefix + label/dots + page_num)
    enriched_lines = _assemble_toc_rows(enriched_lines)
    for el in enriched_lines:
        el.setdefault("text_bbox", el["bbox"])
        el.setdefault("col_idx", _col_for_bbox(el["text_bbox"]))

    # Step 4: Group lines belonging to the same column/paragraph block (cohesive across PyMuPDF orig_block splits,
    # tall leading inline icon indents, centered short last lines, and graphic runaround bands)
    enriched_lines.sort(key=lambda r: (r["col_idx"], round(r["text_bbox"].y, 1), r["text_bbox"].x))
    grouped_blocks: list[dict[str, Any]] = []

    horiz_borders = [
        seg for seg in (border_segments or []) if seg.height <= 4.0 and seg.width >= 15.0
    ]

    for ln in enriched_lines:
        ln_txt_strip = ln["text"].lstrip()
        starts_with_icon = ln_txt_strip.startswith("[ICON_")
        starts_new_bullet = bool(BULLET_START_RE.match(ln_txt_strip))
        is_toc_ln = bool(ln.get("toc_structure")) or bool(DOT_LEADER_LINE_RE.search(ln["text"]))
        matched_grp: dict[str, Any] | None = None
        ln_tb: BBoxPt = ln["text_bbox"]

        if not starts_new_bullet and not is_toc_ln:
            for cand_grp in reversed(grouped_blocks):
                same_col = cand_grp["col_idx"] == ln["col_idx"]
                short_tail_of_fullwidth = (
                    cand_grp["col_idx"] == -1
                    and ln["col_idx"] == 0
                    and abs(ln_tb.x - cand_grp["text_bbox"].x) <= 10.0
                )
                if not same_col and not short_tail_of_fullwidth:
                    continue
                prev_ln = cand_grp["lines"][-1]
                prev_tb: BBoxPt = prev_ln["text_bbox"]
                if prev_ln.get("toc_structure") or DOT_LEADER_LINE_RE.search(prev_ln["text"]):
                    continue
                v_gap = ln_tb.y - prev_tb.y1
                if v_gap > max(prev_ln["font_size_pt"] * 2.5, 36.0):
                    if same_col:
                        break
                    continue

                same_style = (
                    abs(ln["font_size_pt"] - prev_ln["font_size_pt"]) <= 0.8
                    and ln["is_bold"] == prev_ln["is_bold"]
                    and ln["is_italic"] == prev_ln["is_italic"]
                    and ln["color_hex"] == prev_ln["color_hex"]
                    and abs(ln["rotation_deg"] - prev_ln["rotation_deg"]) <= 0.5
                    and abs(ln["rotation_deg"]) <= 1.0
                )
                horiz_overlap = (
                    min(ln_tb.x1, cand_grp["bbox"].x1) - max(ln_tb.x, cand_grp["bbox"].x)
                ) > 4.0
                same_orig_block = cand_grp["orig_block"] == ln["orig_block"]
                max_v_gap = (
                    max(prev_ln["font_size_pt"] * 0.72, 6.0)
                    if same_orig_block
                    else max(prev_ln["font_size_pt"] * 0.62, 5.5)
                )
                tight_leading = -2.5 <= v_gap <= max_v_gap
                if not (same_style and horiz_overlap and tight_leading):
                    continue

                # Never glue stacked table rows separated by a horizontal border line
                if horiz_borders:
                    sep_by_border = any(
                        (prev_tb.y1 - 1.5 <= hseg.y <= ln_tb.y + 1.5)
                        and (min(hseg.x1, max(prev_tb.x1, ln_tb.x1)) - max(hseg.x, min(prev_tb.x, ln_tb.x)) >= 12.0)
                        for hseg in horiz_borders
                    )
                    if sep_by_border:
                        continue

                # Keep stacked icon-bullet legend entries separate (e.g. "[ICON_01] Gold..." / "[ICON_02] Wood...")
                prev_txt_stripped = prev_ln["text"].rstrip()
                if starts_with_icon and (
                    (not same_orig_block)
                    or prev_ln["text"].lstrip().startswith("[ICON_")
                    or (prev_txt_stripped and prev_txt_stripped[-1] in ".!?:")
                ):
                    continue

                # Guard against merging genuinely distinct paragraphs/rows when PyMuPDF split orig_block
                if not same_orig_block:
                    grp_max_w = max(l["text_bbox"].width for l in cand_grp["lines"])
                    # Reject merging after a completed sentence when clearly ending a paragraph/1-line cell
                    if prev_txt_stripped and prev_txt_stripped[-1] in ".!?":
                        if len(cand_grp["lines"]) >= 2 and prev_tb.width < grp_max_w * 0.72:
                            continue
                        if len(cand_grp["lines"]) == 1 and v_gap >= prev_ln["font_size_pt"] * 0.35:
                            continue
                    # If internal line gap is already known, reject inter-paragraph gaps > internal gap + 2.2pt
                    if len(cand_grp["lines"]) >= 2:
                        internal_gaps = [
                            cand_grp["lines"][k]["text_bbox"].y - cand_grp["lines"][k - 1]["text_bbox"].y1
                            for k in range(1, len(cand_grp["lines"]))
                        ]
                        med_gap = float(np.median(internal_gaps))
                        if v_gap > med_gap + 2.5:
                            continue

                # Keep consecutive short "Role: Name" credit/metadata rows as independent 1-line blocks at exact Y
                prev_txt_s = prev_ln["text"].strip()
                cur_txt_s = ln["text"].strip()
                if (
                    len(prev_txt_s) <= 72
                    and len(cur_txt_s) <= 72
                    and CREDIT_ROLE_LINE_RE.match(prev_txt_s)
                    and CREDIT_ROLE_LINE_RE.match(cur_txt_s)
                ):
                    continue

                # Case 1 (SPLIT): union newly collides with a large protected mockup_zone
                if mockup_zones:
                    cand_union = _union_bbox(cand_grp["bbox"], ln["bbox"])
                    hits_new_mockup = False
                    for mz in mockup_zones:
                        u_ov = _intersection_area(cand_union, mz)
                        if u_ov > 80.0:
                            base_ov = max(
                                _intersection_area(cand_grp["bbox"], mz),
                                _intersection_area(ln["bbox"], mz),
                            )
                            if u_ov > base_ov + 80.0:
                                hits_new_mockup = True
                                break
                    if hits_new_mockup:
                        continue

                ln_cx = ln_tb.x + ln_tb.width * 0.5
                prev_cx = prev_tb.x + prev_tb.width * 0.5
                grp_cx = cand_grp["text_bbox"].x + cand_grp["text_bbox"].width * 0.5
                is_centered_stack = abs(ln_cx - prev_cx) <= 8.0 and abs(ln_cx - grp_cx) <= 10.0

                # Collect tall inline icons already claimed by lines in cand_grp as valid notch occupants
                grp_icon_boxes = [
                    ic.orig_bbox_pt
                    for gln in cand_grp["lines"]
                    for ic in gln.get("inline_icons", [])
                ]
                notch_obstacles = list(non_mockup_obstacles) + grp_icon_boxes

                # Left-margin jump: keep together for centered stacked lists, tall leading icon indents,
                # or Case 2 runaround around a non-mockup icon
                left_jump = abs(ln_tb.x - prev_tb.x)
                if left_jump >= max(20.0, prev_ln["font_size_pt"] * 2.0) and not is_centered_stack:
                    if ln_tb.x < prev_tb.x:
                        notch = BBoxPt(
                            x=ln_tb.x - 4.0,
                            y=cand_grp["bbox"].y - 4.0,
                            width=(prev_tb.x - ln_tb.x) + 8.0,
                            height=cand_grp["bbox"].height + 8.0,
                        )
                    else:
                        notch = BBoxPt(
                            x=prev_tb.x - 4.0,
                            y=ln_tb.y - 4.0,
                            width=(ln_tb.x - prev_tb.x) + 8.0,
                            height=max(ln_tb.height, 20.0) + 8.0,
                        )
                    has_left_notch_obs = any(
                        obs.intersects(notch) and _intersection_area(obs, notch) >= 40.0
                        for obs in notch_obstacles
                    )
                    if not has_left_notch_obs:
                        continue

                # Right-edge expansion: Case 1 splits around mockup_zones; Case 2 keeps non-mockup icon runarounds together
                grp_max_x1 = max(l["text_bbox"].x1 for l in cand_grp["lines"])
                if len(cand_grp["lines"]) >= 2 and (ln_tb.x1 - grp_max_x1) >= 30.0:
                    has_right_mockup = any(
                        grp_max_x1 - 12.0 <= mz.x <= ln_tb.x1 + 25.0
                        and (min(cand_grp["bbox"].y1, mz.y1) - max(cand_grp["bbox"].y, mz.y) > 4.0)
                        for mz in mockup_zones
                    )
                    if has_right_mockup:
                        continue
                    if not is_centered_stack:
                        right_notch = BBoxPt(
                            x=grp_max_x1 - 6.0,
                            y=cand_grp["bbox"].y - 4.0,
                            width=(ln_tb.x1 - grp_max_x1) + 18.0,
                            height=cand_grp["bbox"].height + 8.0,
                        )
                        has_right_graphic_obs = any(
                            obs.intersects(right_notch) and _intersection_area(obs, right_notch) >= 40.0
                            for obs in notch_obstacles
                        )
                        if not has_right_graphic_obs:
                            continue

                matched_grp = cand_grp
                break

        if matched_grp is not None:
            matched_grp["lines"].append(ln)
            matched_grp["bbox"] = _union_bbox(matched_grp["bbox"], ln["bbox"])
            matched_grp["text_bbox"] = _union_bbox(matched_grp["text_bbox"], ln_tb)
            matched_grp["orig_block"] = ln["orig_block"]
        else:
            grouped_blocks.append(
                {
                    "orig_block": ln["orig_block"],
                    "col_idx": ln["col_idx"],
                    "lines": [ln],
                    "bbox": ln["bbox"],
                    "text_bbox": ln_tb,
                }
            )

    # Step 5: Materialize block attributes (text join, column-aware alignment, flow_bands, halo detection)
    page_width = float(page.rect.width)
    # Estimate body text column intervals so column-centered headings (e.g. left/right half of a 2-col spread) are recognized
    body_cols: list[tuple[float, float]] = []
    for grp in grouped_blocks:
        gb = grp["bbox"]
        if len(grp["lines"]) >= 2 and gb.width >= page_width * 0.28:
            merged_col = False
            for idx_c, (cl, cr) in enumerate(body_cols):
                if abs(gb.x - cl) <= 22.0 and abs(gb.x1 - cr) <= 28.0:
                    body_cols[idx_c] = (min(cl, gb.x), max(cr, gb.x1))
                    merged_col = True
                    break
            if not merged_col:
                body_cols.append((gb.x, gb.x1))

    out_blocks: list[dict[str, Any]] = []
    for grp in grouped_blocks:
        lines = grp["lines"]
        bbox = grp["bbox"]
        first = lines[0]
        toc_struct = first.get("toc_structure") if len(lines) == 1 else None

        # Infer text alignment first (also guides stacked centered list joins and flow_bands)
        alignment = "left"
        if toc_struct is not None:
            alignment = "left"
        elif len(lines) >= 2:
            lefts = [l["bbox"].x for l in lines]
            rights = [l["bbox"].x1 for l in lines]
            centers = [(l["bbox"].x + l["bbox"].x1) * 0.5 for l in lines]
            left_spread = max(lefts) - min(lefts)
            center_spread = max(centers) - min(centers)
            right_spread = max(rights) - min(rights)
            is_bullet_or_num = bool(BULLET_START_RE.match(lines[0]["text"]))
            is_centered_geom = (center_spread <= 3.0 and left_spread > 4.0) or (
                center_spread <= 1.5
                and left_spread >= 1.5
                and right_spread >= 1.5
                and center_spread <= min(left_spread, right_spread) * 0.45
            )
            if not is_bullet_or_num and is_centered_geom:
                alignment = "center"
            elif not is_bullet_or_num and right_spread <= 2.5 and left_spread > 4.0:
                alignment = "right"
        else:
            box_center = bbox.x + bbox.width * 0.5
            if bbox.x > page_width * 0.12 and abs(box_center - page_width * 0.5) <= page_width * 0.05:
                alignment = "center"
            elif first["font_size_pt"] >= 12.0 or first["text"].isupper():
                for cl, cr in body_cols:
                    col_w = cr - cl
                    if col_w >= page_width * 0.28 and bbox.x >= cl + 16.0 and bbox.x1 <= cr - 16.0:
                        col_cx = (cl + cr) * 0.5
                        if abs(box_center - col_cx) <= 14.0:
                            alignment = "center"
                            break

        # Join wrapped lines cleanly (preserving '\n' for stacked centered item lists, de-hyphenating prose)
        use_newline_join = _is_stacked_centered_item_list(lines, alignment)
        joined = lines[0]["text"]
        all_icons: list[InlineIconRef] = list(lines[0]["inline_icons"])
        for nxt_ln in lines[1:]:
            nxt_txt = nxt_ln["text"]
            if use_newline_join:
                joined = f"{joined}\n{nxt_txt}"
            elif (
                joined.endswith("-")
                and len(joined) >= 2
                and joined[-2].isalpha()
                and nxt_txt
                and nxt_txt[0].islower()
            ):
                joined = joined[:-1] + nxt_txt
            else:
                joined = f"{joined} {nxt_txt}"
            all_icons.extend(nxt_ln["inline_icons"])

        flow_obs = list(effective_obstacles) + [ic.orig_bbox_pt for ic in all_icons]
        flow_bands = _compute_flow_bands(lines, flow_obs, alignment)
        orig_line_rects = [l.get("text_bbox", l["bbox"]) for l in lines]
        needs_halo = _sample_dark_bg_needs_halo(page_rgb, bbox, first["text_rgb"], scale=page_rgb_scale)

        # Measure real vertical line pitch from consecutive text lines inside this paragraph
        line_pitch_pt = 0.0
        if len(lines) >= 2 and abs(first["rotation_deg"]) <= 1.0:
            deltas = []
            for idx_k in range(1, len(lines)):
                dy = lines[idx_k].get("text_bbox", lines[idx_k]["bbox"]).y - lines[idx_k - 1].get(
                    "text_bbox", lines[idx_k - 1]["bbox"]
                ).y
                if dy >= first["font_size_pt"] * 0.78:
                    deltas.append(dy)
            if deltas:
                line_pitch_pt = round(float(np.median(deltas)), 2)

        out_blocks.append(
            {
                "bbox": bbox,
                "text": joined,
                "font_name": first["font_name"],
                "font_size_pt": round(first["font_size_pt"], 2),
                "color_hex": first["color_hex"],
                "text_rgb": first["text_rgb"],
                "is_bold": first["is_bold"],
                "is_italic": first["is_italic"],
                "is_serif": first["is_serif"],
                "alignment": alignment,
                "rotation_deg": first["rotation_deg"],
                "needs_stroke_halo": needs_halo,
                "inline_icons": all_icons,
                "flow_bands": flow_bands,
                "orig_line_rects": orig_line_rects,
                "toc_structure": toc_struct,
                "line_pitch_pt": line_pitch_pt,
                "optical_font_size_pt": 0.0,
                "_col_idx": grp["col_idx"],
                "_raw_lines": lines,
            }
        )

    # Calibrate unified per-style-tier line_pitch_pt (for single-line blocks) & optical_font_size_pt
    ref_fonts = _get_optical_ref_fonts()
    tier_pitches: dict[tuple[float, bool], list[float]] = {}
    tier_width_ratios: dict[tuple[float, bool, bool], list[float]] = {}

    for blk in out_blocks:
        fs_tier = round(blk["font_size_pt"] * 2.0) / 2.0
        if blk["line_pitch_pt"] > 0.0:
            tier_pitches.setdefault((fs_tier, bool(blk["is_bold"])), []).append(blk["line_pitch_pt"])

        if abs(blk["rotation_deg"]) <= 1.0 and ref_fonts and blk.get("toc_structure") is None:
            fk = (
                "bold_italic"
                if (blk["is_bold"] and blk["is_italic"])
                else ("bold" if blk["is_bold"] else ("italic" if blk["is_italic"] else "regular"))
            )
            rfont = ref_fonts.get(fk) or ref_fonts.get("regular")
            if rfont is not None:
                for ln in blk.get("_raw_lines", []):
                    plain = _ICON_TOKEN_STRIP_RE.sub("", ln["text"]).strip()
                    if len(plain) < 12 or "   " in plain or ln.get("inline_icons"):
                        continue
                    orig_w = float(ln.get("text_bbox", ln["bbox"]).width)
                    ref_w = float(rfont.text_length(plain, fontsize=ln["font_size_pt"]))
                    if orig_w > 12.0 and ref_w > 12.0:
                        ratio = orig_w / ref_w
                        if 0.50 <= ratio <= 1.25:
                            tier_width_ratios.setdefault(
                                (fs_tier, bool(blk["is_bold"]), bool(blk["is_italic"])), []
                            ).append(ratio)

    tier_med_pitch = {k: round(float(np.median(v)), 2) for k, v in tier_pitches.items() if v}
    tier_med_ratio = {
        k: max(0.72, min(1.04, float(np.median(v)))) for k, v in tier_width_ratios.items() if v
    }

    for blk in out_blocks:
        blk.pop("_raw_lines", None)
        fs_tier = round(blk["font_size_pt"] * 2.0) / 2.0
        if blk["line_pitch_pt"] <= 0.0:
            blk["line_pitch_pt"] = tier_med_pitch.get((fs_tier, bool(blk["is_bold"])), 0.0)
        tier_key = (fs_tier, bool(blk["is_bold"]), bool(blk["is_italic"]))
        ratio = tier_med_ratio.get(
            tier_key,
            tier_med_ratio.get((fs_tier, bool(blk["is_bold"]), False), 1.0),
        )
        blk["optical_font_size_pt"] = round(max(4.5, blk["font_size_pt"] * ratio), 2)

    out_blocks.sort(key=lambda b: (round(b["bbox"].y, 1), b["bbox"].x))
    return out_blocks


def _assign_block_categories(
    page_blocks: list[dict[str, Any]],
    page_width: float,
    doc_type: str,
    pdf_stem: str,
    glossary: GlossaryDoc | None,
) -> None:
    if not page_blocks:
        return

    sizes = sorted(b["font_size_pt"] for b in page_blocks)
    body_sizes = sorted(b["font_size_pt"] for b in page_blocks if len(b["text"].strip()) >= 25)
    median_size = body_sizes[len(body_sizes) // 2] if body_sizes else (sizes[len(sizes) // 2] if sizes else 10.0)

    page_text_concat = " ".join(b["text"] for b in page_blocks[:12])
    has_appendix_context = (
        doc_type in {"Appendix", "Glossary"}
        or bool(APPENDIX_HINT_RE.search(page_text_concat))
        or bool(APPENDIX_HINT_RE.search(pdf_stem.replace("_", " ")))
    )
    has_index_context = doc_type == "Glossary" or bool(INDEX_HINT_RE.search(page_text_concat))

    glossary_keep_set: set[str] = set()
    if glossary is not None:
        for term in glossary.terms:
            if term.policy == "KEEP_ORIGINAL" and term.source_term.strip():
                glossary_keep_set.add(term.source_term.strip().casefold())

    for idx, blk in enumerate(page_blocks):
        txt = blk["text"].strip()
        bbox: BBoxPt = blk["bbox"]
        folded = txt.casefold()

        # 0. Structured TOC / dot-leader row
        if blk.get("toc_structure") is not None:
            blk["category"] = "TOC_ROW"
            continue

        # 1. Explicit glossary KEEP_ORIGINAL short entry -> CARD_NAME
        if folded in glossary_keep_set and len(txt.split()) <= 6:
            blk["category"] = "CARD_NAME"
            continue

        # 2. Heading check
        is_large_heading = (
            (blk["font_size_pt"] >= median_size * 1.22 and (blk["is_bold"] or blk["font_size_pt"] >= 13.5))
            and len(txt) <= 95
        ) or (
            txt.isupper()
            and blk["is_bold"]
            and 3 <= len(txt) <= 55
            and (bbox.y < 120.0 or blk["font_size_pt"] >= median_size * 1.12)
        )
        if is_large_heading:
            blk["category"] = "HEADING"
            continue

        # 3. Heuristic CARD_NAME check: narrow left column + bold title-cased 1-4 words + wider description on same row
        has_row_partner = False
        has_wider_right_desc = False
        for j, other in enumerate(page_blocks):
            if j == idx:
                continue
            ob: BBoxPt = other["bbox"]
            same_row = abs(ob.y - bbox.y) <= max(bbox.height, 14.0) or _vertical_overlap_ratio(bbox, ob) >= 0.35
            if same_row:
                has_row_partner = True
                if ob.x >= bbox.x1 - 2.0 and (ob.width > bbox.width * 1.1 or len(other["text"]) > len(txt) + 8):
                    has_wider_right_desc = True

        if (
            has_appendix_context
            and bbox.x < page_width * 0.28
            and bbox.width < page_width * 0.42
            and blk["is_bold"]
            and has_wider_right_desc
            and _is_title_cased_noun_phrase(txt)
        ):
            blk["category"] = "CARD_NAME"
            continue

        # 4. Proper noun index line check
        if has_index_context and blk["is_bold"] and _is_title_cased_noun_phrase(txt):
            blk["category"] = "PROPER_NOUN_INDEX"
            continue

        # 5. Rotated labels or short isolated callout labels
        if abs(blk["rotation_deg"]) > 1.0:
            blk["category"] = "CALLOUT"
            continue

        if has_row_partner:
            blk["category"] = "TABLE_CELL"
            continue

        if len(txt.split()) <= 7 and bbox.width < page_width * 0.35 and not txt.endswith("."):
            blk["category"] = "CALLOUT"
        else:
            blk["category"] = "BODY"


def _write_glossary_candidates(records: list[TextBlockRecord], out_tsv: Path) -> None:
    counts: Counter[str] = Counter()
    suggested_cat: dict[str, str] = {}

    for rec in records:
        if rec.auto_locked:
            if rec.category in {"CARD_NAME", "PROPER_NOUN_INDEX"} and 2 <= len(rec.source_text) <= 45:
                counts[rec.source_text] += 2
                suggested_cat.setdefault(rec.source_text, "Card")
            continue
        if rec.category == "HEADING":
            clean_h = rec.source_text.strip(" .:;-")
            if 3 <= len(clean_h) <= 40:
                counts[clean_h] += 2
                suggested_cat.setdefault(clean_h, "Heading")
        for match in CAP_TERM_RE.finditer(rec.source_text):
            phrase = match.group(0).strip()
            if phrase.lower() in CANDIDATE_STOPWORDS or len(phrase) < 3:
                continue
            counts[phrase] += 1
            suggested_cat.setdefault(phrase, "Mechanic")

    lines = ["term\tcount\tsuggested_category\n"]
    for term, cnt in counts.most_common(100):
        if cnt < 1:
            continue
        lines.append(f"{_escape_tsv_field(term)}\t{cnt}\t{suggested_cat.get(term, 'Mechanic')}\n")
    out_tsv.write_text("".join(lines), encoding="utf-8")


def _extract_single_page_from_page(
    page: fitz.Page,
    page_num: int,
    assets_dir: Path,
    doc_type: str,
    pdf_stem: str,
    active_glossary: GlossaryDoc | None,
) -> tuple[PageInfo, list[dict[str, Any]]]:
    width_pt = float(page.rect.width)
    height_pt = float(page.rect.height)
    rotation = int(page.rotation)
    is_spread = width_pt > height_pt * 1.15

    no_img_raw_flags = getattr(fitz, "TEXTFLAGS_RAWDICT", 0) & ~getattr(fitz, "TEXT_PRESERVE_IMAGES", 0)
    raw_dict = page.get_text("rawdict", flags=no_img_raw_flags) if no_img_raw_flags else page.get_text("rawdict")
    t_blocks = _normalize_rawdict_blocks(raw_dict)
    image_rects, drawing_rects = _collect_image_and_drawing_rects(page)
    page_kind = _classify_page_kind(page, t_blocks, image_rects)
    mockup_zones = find_protected_mockup_zones(page, t_blocks, image_rects, drawing_rects)

    # Render 144-DPI RGB snapshot once per page for occlusion filtering & dark-background stroke halo sampling
    page_rgb_scale = 2.0
    pix = page.get_pixmap(matrix=fitz.Matrix(page_rgb_scale, page_rgb_scale), alpha=False)
    page_rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)

    graphic_obstacles, border_segments = _collect_graphic_obstacles_and_borders(
        page=page,
        t_blocks=t_blocks,
        mockup_zones=mockup_zones,
        page_rgb=page_rgb,
        page_rgb_scale=page_rgb_scale,
    )

    logical_blocks = _extract_page_logical_blocks(
        page=page,
        page_num=page_num,
        text_blocks=t_blocks,
        mockup_zones=mockup_zones,
        assets_dir=assets_dir,
        page_rgb=page_rgb,
        image_rects=image_rects,
        graphic_obstacles=graphic_obstacles,
        page_rgb_scale=page_rgb_scale,
        border_segments=border_segments,
    )

    if not logical_blocks and page_kind == "SCAN":
        logical_blocks = _try_ocr_scan_page(
            page,
            page_num,
            mockup_zones,
            page_rgb,
            page_rgb_scale=page_rgb_scale,
        )

    # Exclude small icons that were extracted as reflowable inline icons from static graphic_obstacles
    inline_icon_boxes = [
        ic.orig_bbox_pt for blk in logical_blocks for ic in blk.get("inline_icons", [])
    ]
    if inline_icon_boxes:
        graphic_obstacles = [
            obs
            for obs in graphic_obstacles
            if obs.area() >= 700.0
            or not any(obs.intersects(icb, padding=1.0) for icb in inline_icon_boxes)
        ]

    pinfo = PageInfo(
        page_number=page_num,
        width_pt=round(width_pt, 2),
        height_pt=round(height_pt, 2),
        rotation=rotation,
        page_kind=page_kind,
        is_spread=is_spread,
        protected_mockup_zones=mockup_zones,
        graphic_obstacles=graphic_obstacles,
        border_segments=border_segments,
    )
    _assign_block_categories(
        page_blocks=logical_blocks,
        page_width=width_pt,
        doc_type=doc_type,
        pdf_stem=pdf_stem,
        glossary=active_glossary,
    )
    return pinfo, logical_blocks


def _extract_single_page_worker(
    input_pdf_str: str,
    page_idx: int,
    assets_dir: Path,
    doc_type: str,
    pdf_stem: str,
    active_glossary: GlossaryDoc | None,
) -> tuple[int, PageInfo, list[dict[str, Any]]]:
    """Thread-safe extraction worker opening its own isolated fitz.Document handle."""
    wdoc = fitz.open(input_pdf_str)
    try:
        if wdoc.is_encrypted or wdoc.needs_pass:
            wdoc.authenticate("")
        pinfo, blocks = _extract_single_page_from_page(
            page=wdoc[page_idx],
            page_num=page_idx + 1,
            assets_dir=assets_dir,
            doc_type=doc_type,
            pdf_stem=pdf_stem,
            active_glossary=active_glossary,
        )
        return page_idx, pinfo, blocks
    finally:
        wdoc.close()


def extract_pdf(
    input_pdf: Path,
    ws_dir: Path,
    preview_pages: int | None = None,
    batch_size: int = 80,
    glossary: GlossaryDoc | None = None,
) -> dict[str, Any]:
    """Extract PDF geometry, mockup zones, inline icons, unique strings, and unlocked translation batches."""
    input_pdf = Path(input_pdf).resolve()
    ws_dir = Path(ws_dir).resolve()
    ws_dir.mkdir(parents=True, exist_ok=True)
    batches_dir = ws_dir / "batches"
    assets_dir = ws_dir / "assets"
    comparisons_dir = ws_dir / "comparisons"
    batches_dir.mkdir(exist_ok=True)
    assets_dir.mkdir(exist_ok=True)
    comparisons_dir.mkdir(exist_ok=True)

    doc = fitz.open(str(input_pdf))
    try:
        if doc.is_encrypted:
            if not doc.authenticate(""):
                raise PermissionError(
                    f"File PDF '{input_pdf.name}' bị khóa mật khẩu đọc (user password). Vui lòng mở khóa trước."
                )

        total_pages = len(doc)
        if preview_pages is not None and preview_pages > 0:
            processed_pages = min(total_pages, int(preview_pages))
        else:
            processed_pages = total_pages

        # Gather page 1 top lines for Game Title & Document Type inference
        page1_texts: list[str] = []
        if total_pages >= 1:
            no_img_dict_flags = getattr(fitz, "TEXTFLAGS_DICT", 0) & ~getattr(fitz, "TEXT_PRESERVE_IMAGES", 0)
            p0_dict = doc[0].get_text("dict", flags=no_img_dict_flags) if no_img_dict_flags else doc[0].get_text("dict")
            for blk in p0_dict.get("blocks", []):
                if blk.get("type", 0) != 0:
                    continue
                for ln in blk.get("lines", []):
                    t = "".join(str(s.get("text", "")) for s in ln.get("spans", [])).strip()
                    if t:
                        page1_texts.append(t)

        game_title, doc_type = infer_game_and_doctype(page1_texts, input_pdf.stem, total_pages)

        # Resolve active glossary: explicit arg -> workspace 03_Terminology_Glossary.json -> saved user/bundled glossary
        active_glossary = glossary
        ws_glossary_path = ws_dir / "03_Terminology_Glossary.json"
        if active_glossary is None and ws_glossary_path.exists():
            try:
                active_glossary = GlossaryDoc.from_dict(
                    json.loads(ws_glossary_path.read_text(encoding="utf-8"))
                )
            except Exception:
                active_glossary = None
        if active_glossary is None:
            active_glossary = load_matching_glossary(game_title)

        if active_glossary is not None and not ws_glossary_path.exists():
            ws_glossary_path.write_text(
                json.dumps(active_glossary.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        page_infos: list[PageInfo] = []
        raw_page_records: list[tuple[int, dict[str, Any]]] = []

        if processed_pages >= 6:
            # Close main handle before launching parallel workers so memory isn't duplicated
            doc.close()
            doc = None
            max_workers = min(4, max(2, os.cpu_count() or 2), processed_pages)
            input_str = str(input_pdf)
            by_idx: dict[int, tuple[PageInfo, list[dict[str, Any]]]] = {}
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = [
                    pool.submit(
                        _extract_single_page_worker,
                        input_str,
                        page_idx,
                        assets_dir,
                        doc_type,
                        input_pdf.stem,
                        active_glossary,
                    )
                    for page_idx in range(processed_pages)
                ]
                for fut in futures:
                    idx_res, pinfo_res, blocks_res = fut.result()
                    by_idx[idx_res] = (pinfo_res, blocks_res)
            for page_idx in range(processed_pages):
                pinfo_res, blocks_res = by_idx[page_idx]
                page_infos.append(pinfo_res)
                for blk in blocks_res:
                    raw_page_records.append((page_idx + 1, blk))
        else:
            for page_idx in range(processed_pages):
                pinfo_res, blocks_res = _extract_single_page_from_page(
                    page=doc[page_idx],
                    page_num=page_idx + 1,
                    assets_dir=assets_dir,
                    doc_type=doc_type,
                    pdf_stem=input_pdf.stem,
                    active_glossary=active_glossary,
                )
                page_infos.append(pinfo_res)
                for blk in blocks_res:
                    raw_page_records.append((page_idx + 1, blk))
    finally:
        if doc is not None:
            doc.close()

    # Track active section heading hierarchy in column-aware reading order per page
    # (prevents a right-column heading from overwriting section_path for left-column blocks below it)
    section_outline: list[str] = []
    seen_sections: set[str] = set()
    current_section = ""
    records_by_page_for_sec: dict[int, list[dict[str, Any]]] = {}
    for page_num, blk in raw_page_records:
        records_by_page_for_sec.setdefault(page_num, []).append(blk)

    for page_num in sorted(records_by_page_for_sec.keys()):
        p_blks = records_by_page_for_sec[page_num]
        # Partition page into vertical bands separated by full-width headings (col_idx == -1)
        fw_heading_ys = sorted(
            b["bbox"].y
            for b in p_blks
            if b["category"] == "HEADING" and b.get("_col_idx", 0) == -1
        )

        def _band_id(y_val: float) -> int:
            bid = 0
            for hy in fw_heading_ys:
                if y_val >= hy - 1.5:
                    bid += 1
            return bid

        ordered_for_sec = sorted(
            p_blks,
            key=lambda b: (
                _band_id(b["bbox"].y),
                b.get("_col_idx", 0),
                round(b["bbox"].y, 1),
                b["bbox"].x,
            ),
        )
        for blk in ordered_for_sec:
            if blk["category"] == "HEADING":
                clean_heading = " ".join(_ICON_TOKEN_STRIP_RE.sub(" ", blk["text"]).split()).strip(" .:;-")
                if 2 <= len(clean_heading) <= 68:
                    current_section = clean_heading
                    folded_sec = clean_heading.casefold()
                    if folded_sec not in seen_sections:
                        seen_sections.add(folded_sec)
                        section_outline.append(clean_heading)
            blk["section_path"] = current_section
            blk.pop("_col_idx", None)

    # Deduplicate strings (S0001..SNNNN) in deterministic page/block order
    dedup_key_to_str_id: dict[tuple[str, bool], str] = {}
    unique_rows: list[dict[str, Any]] = []
    all_records: list[TextBlockRecord] = []
    per_page_counter: Counter[int] = Counter()
    sample_intro_lines: list[str] = []

    for page_num, blk in raw_page_records:
        per_page_counter[page_num] += 1
        block_id = f"P{page_num:02d}_B{per_page_counter[page_num]:03d}"
        src_text = blk["text"]
        category = blk["category"]

        if page_num <= 2 and category == "BODY" and len(sample_intro_lines) < 12:
            clean_sample = " ".join(_ICON_TOKEN_STRIP_RE.sub(" ", src_text).split()).strip()
            if len(clean_sample) >= 20:
                sample_intro_lines.append(clean_sample[:240])

        section_path = str(blk.get("section_path", ""))

        auto_locked, locked_val, _reason = classify_auto_locked_string(src_text, category, active_glossary)
        dedup_key = (src_text, auto_locked)
        str_id = dedup_key_to_str_id.get(dedup_key)
        if str_id is None:
            str_id = f"S{len(unique_rows) + 1:04d}"
            dedup_key_to_str_id[dedup_key] = str_id
            unique_rows.append(
                {
                    "str_id": str_id,
                    "category": category,
                    "section_path": section_path,
                    "auto_locked": auto_locked,
                    "locked_translation": locked_val,
                    "source_text": src_text,
                }
            )

        rec = TextBlockRecord(
            block_id=block_id,
            str_id=str_id,
            page_number=page_num,
            category=category,
            source_text=src_text,
            bbox_pt=blk["bbox"],
            font_name=blk["font_name"],
            font_size_pt=blk["font_size_pt"],
            color_hex=blk["color_hex"],
            is_bold=blk["is_bold"],
            is_italic=blk["is_italic"],
            is_serif=blk["is_serif"],
            alignment=blk["alignment"],
            rotation_deg=blk["rotation_deg"],
            needs_stroke_halo=blk["needs_stroke_halo"],
            stroke_color_hex="#000000",
            inline_icons=blk["inline_icons"],
            auto_locked=auto_locked,
            locked_translation=locked_val,
            flow_bands=blk.get("flow_bands", []),
            orig_line_rects=blk.get("orig_line_rects", []),
            toc_structure=blk.get("toc_structure"),
            line_pitch_pt=float(blk.get("line_pitch_pt", 0.0) or 0.0),
            optical_font_size_pt=float(blk.get("optical_font_size_pt", 0.0) or 0.0),
            section_path=str(blk.get("section_path", "") or ""),
        )
        all_records.append(rec)

    # 1. Write 01_Page_Analysis.json
    page_analysis = {
        "document_name": input_pdf.name,
        "game_title": game_title,
        "doc_type": doc_type,
        "total_pages": total_pages,
        "processed_pages": processed_pages,
        "pages": [p.to_dict() for p in page_infos],
    }
    (ws_dir / "01_Page_Analysis.json").write_text(
        json.dumps(page_analysis, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # 1.5 Write starter 02_Game_Context_Profile.json (preserve user-enriched profile if already present)
    context_profile_path = ws_dir / "02_Game_Context_Profile.json"
    if not context_profile_path.exists():
        starter_profile = GameContextProfile(
            game_title=game_title,
            doc_type=doc_type,
            theme_and_setting="",
            player_role_and_goal="",
            tone_style="Tự nhiên, chuẩn ngữ cảnh trò chơi; phân biệt vật phẩm in chữ gốc (COMPONENT_LABEL) với biểu tượng không chữ (CONTEXTUAL_VI).",
            component_overview="",
            section_outline=section_outline[:60],
            sample_intro_lines=sample_intro_lines,
            confirmed=False,
        )
        context_profile_path.write_text(
            json.dumps(starter_profile.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # 2. Write layout_boxes.json
    (ws_dir / "layout_boxes.json").write_text(
        json.dumps({"blocks": [r.to_dict() for r in all_records]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # 3. Write strings_unique.tsv
    unique_tsv_lines = ["str_id\tcategory\tauto_locked\tsource_text\n"]
    for row in unique_rows:
        unique_tsv_lines.append(
            f"{row['str_id']}\t{row['category']}\t{'true' if row['auto_locked'] else 'false'}\t{_escape_tsv_field(row['source_text'])}\n"
        )
    (ws_dir / "strings_unique.tsv").write_text("".join(unique_tsv_lines), encoding="utf-8")

    # 4. Write glossary_candidates.tsv
    _write_glossary_candidates(all_records, ws_dir / "glossary_candidates.tsv")

    # 5. Initialize/merge translations_map.json with all auto_locked entries
    translations_path = ws_dir / "translations_map.json"
    translations_map: dict[str, str] = {}
    if translations_path.exists():
        try:
            existing_map = json.loads(translations_path.read_text(encoding="utf-8"))
            if isinstance(existing_map, dict):
                translations_map.update({str(k): str(v) for k, v in existing_map.items() if str(v).strip()})
        except Exception:
            pass

    for row in unique_rows:
        if row["auto_locked"]:
            translations_map[row["str_id"]] = row["locked_translation"]

    translations_path.write_text(
        json.dumps(translations_map, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # 6. Write unlocked translation batches: batches/batch_001.tsv .. batch_NNN.tsv
    for old_batch in batches_dir.glob("batch_*.tsv"):
        if not old_batch.name.endswith((".vi.tsv", "_vi.tsv")):
            old_batch.unlink(missing_ok=True)

    unlocked_rows = [r for r in unique_rows if not r["auto_locked"]]
    effective_batch_size = max(1, int(batch_size))
    total_batches = 0
    for start in range(0, len(unlocked_rows), effective_batch_size):
        total_batches += 1
        chunk = unlocked_rows[start : start + effective_batch_size]
        batch_lines = ["str_id\tcategory\tsection_path\tsource_text\n"]
        for r in chunk:
            sec = _escape_tsv_field(str(r.get("section_path", "")))
            batch_lines.append(
                f"{r['str_id']}\t{r['category']}\t{sec}\t{_escape_tsv_field(r['source_text'])}\n"
            )
        (batches_dir / f"batch_{total_batches:03d}.tsv").write_text(
            "".join(batch_lines),
            encoding="utf-8",
        )

    # 7. Update JobState in ws_dir
    state_file = ws_dir / "progress.json"
    if state_file.exists():
        state = JobState.from_dict(json.loads(state_file.read_text(encoding="utf-8")))
    else:
        state = JobState(
            job_id=ws_dir.name,
            input_pdf=str(input_pdf),
            output_dir=str(input_pdf.parent),
            updated_at=now_iso(),
        )

    state.game_name = game_title
    state.doc_type = doc_type
    state.proposed_filename = build_output_filename(game_title, doc_type)
    state.total_pages = total_pages
    state.preview_pages = preview_pages
    state.total_batches = total_batches
    save_job_state(ws_dir, state)

    return {
        "workspace_dir": str(ws_dir),
        "document_name": input_pdf.name,
        "game_title": game_title,
        "doc_type": doc_type,
        "proposed_filename": state.proposed_filename,
        "total_pages": total_pages,
        "processed_pages": processed_pages,
        "total_blocks": len(all_records),
        "unique_strings": len(unique_rows),
        "auto_locked_count": len(unique_rows) - len(unlocked_rows),
        "unlocked_count": len(unlocked_rows),
        "total_batches": total_batches,
        "inline_icons_count": sum(len(r.inline_icons) for r in all_records),
        "protected_mockup_zones_count": sum(len(p.protected_mockup_zones) for p in page_infos),
        "context_profile_path": str(context_profile_path),
    }


extract_pdf_to_workspace = extract_pdf


def merge_batch_tsv(ws_dir: Path, batch_vi_file: Path) -> int:
    """Merge translated str_id<TAB>target_vi lines (2-, 3-, or 4-col) into translations_map.json and update JobState."""
    ws_dir = Path(ws_dir).resolve()
    batch_vi_file = Path(batch_vi_file).resolve()

    translations_path = ws_dir / "translations_map.json"
    translations_map: dict[str, str] = {}
    if translations_path.exists():
        translations_map = json.loads(translations_path.read_text(encoding="utf-8"))

    raw_content = batch_vi_file.read_text(encoding="utf-8-sig")
    merged_count = 0

    for raw_line in raw_content.splitlines():
        if not raw_line.strip():
            continue
        parts = raw_line.split("\t")
        if len(parts) < 2:
            continue
        str_id = parts[0].strip()
        if not str_id or str_id.lower() == "str_id":
            continue
        if len(parts) >= 4 and parts[1].strip().upper() in KNOWN_CATEGORIES:
            raw_target = "\t".join(parts[3:])
        elif len(parts) >= 3 and parts[1].strip().upper() in KNOWN_CATEGORIES:
            raw_target = "\t".join(parts[2:])
        else:
            raw_target = "\t".join(parts[1:])

        target_vi = _unescape_tsv_field(raw_target.strip("\r\n"))
        translations_map[str_id] = target_vi
        merged_count += 1

    translations_path.write_text(
        json.dumps(translations_map, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    state_file = ws_dir / "progress.json"
    if state_file.exists():
        state = JobState.from_dict(json.loads(state_file.read_text(encoding="utf-8")))
    else:
        state = JobState(
            job_id=ws_dir.name,
            input_pdf="",
            output_dir=str(ws_dir),
            updated_at=now_iso(),
        )

    batch_name = batch_vi_file.name
    if batch_name not in state.completed_batches:
        state.completed_batches.append(batch_name)
    save_job_state(ws_dir, state)
    return merged_count
