from __future__ import annotations

import json
import math
import re
from collections import Counter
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
    GlossaryDoc,
    InlineIconRef,
    JobState,
    PageInfo,
    TextBlockRecord,
)
from vietsub_kit.naming import build_output_filename, infer_game_and_doctype
from vietsub_kit.workspace import load_matching_glossary, now_iso, save_job_state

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
BULLET_START_RE = re.compile(r"^(?:[•●▪▸\-–—*]|\d+[\.\)]|[A-Z][\.\)])\s+")
DOT_LEADER_LINE_RE = re.compile(r"(?:\.\s*){3,}\s*\d+")
CREDIT_ROLE_LINE_RE = re.compile(r"^[A-Z][A-Za-z0-9 &/\-]{1,28}:\s+\S")
KNOWN_CATEGORIES = {"BODY", "HEADING", "CALLOUT", "TABLE_CELL", "CARD_NAME", "PROPER_NOUN_INDEX"}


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


def _sample_dark_bg_needs_halo(page_rgb: np.ndarray, bbox: BBoxPt, text_rgb: tuple[int, int, int]) -> bool:
    """Return True if background around/under bbox has luminance < 95 while text color luminance > 180."""
    text_lum = _luminance(*text_rgb)
    if text_lum <= 180.0:
        return False

    h, w, _ = page_rgb.shape
    if h == 0 or w == 0:
        return False

    x0 = max(0, min(w - 1, int(math.floor(bbox.x))))
    y0 = max(0, min(h - 1, int(math.floor(bbox.y))))
    x1 = max(x0 + 1, min(w, int(math.ceil(bbox.x1))))
    y1 = max(y0 + 1, min(h, int(math.ceil(bbox.y1))))

    ox0 = max(0, x0 - 3)
    oy0 = max(0, y0 - 3)
    ox1 = min(w, x1 + 3)
    oy1 = min(h, y1 + 3)

    patch = page_rgb[oy0:oy1, ox0:ox1].astype(np.float32)
    if patch.size == 0:
        return False
    lum = 0.299 * patch[:, :, 0] + 0.587 * patch[:, :, 1] + 0.114 * patch[:, :, 2]
    # Use 30th percentile so bright foreground glyph strokes don't mask the dark background
    bg_lum = float(np.percentile(lum, 30))
    return bg_lum < 95.0


def _try_ocr_scan_page(
    page: fitz.Page,
    page_num: int,
    mockup_zones: list[BBoxPt],
    page_rgb: np.ndarray,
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
            needs_halo = _sample_dark_bg_needs_halo(page_rgb, bbox, (255, 255, 255))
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


def _extract_page_logical_blocks(
    page: fitz.Page,
    page_num: int,
    text_blocks: list[dict[str, Any]],
    mockup_zones: list[BBoxPt],
    assets_dir: Path,
    page_rgb: np.ndarray,
    image_rects: list[BBoxPt] | None = None,
) -> list[dict[str, Any]]:
    """Extract, icon-splice, and group text lines into clean logical blocks outside mockup zones."""
    all_small_graphics = [
        g for g in collect_page_small_graphics(page) if not is_inside_mockup_zone(g, mockup_zones)
    ]
    # Use trimmed mockup_zones + compact vector/raster icons (excluding bloated shadow wrappers) as wrap obstacles
    obstacle_rects: list[BBoxPt] = list(mockup_zones)
    if image_rects:
        page_area = max(1.0, float(page.rect.width) * float(page.rect.height))
        for ir in image_rects:
            if 600.0 <= ir.area() < 4000.0 and not any(mz.contains(ir, tolerance=4.0) for mz in mockup_zones):
                obstacle_rects.append(ir)

    # Step 1: Collect raw lines outside protected mockup zones
    raw_lines: list[dict[str, Any]] = []
    for b_idx, blk in enumerate(text_blocks):
        if blk.get("type", 0) != 0:
            continue
        for ln in blk.get("lines", []):
            kept_spans: list[dict[str, Any]] = []
            for sp in ln.get("spans", []):
                txt = str(sp.get("text", ""))
                if not txt or not txt.strip() and txt != " ":
                    # Keep space spans only if accompanied by non-empty spans on same line
                    pass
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

    # Step 2: Merge collinear horizontal line fragments bridged by an inline icon or tiny kerning gap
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

    # Step 3: Run inline icon detection on each logical line (preventing duplicate claims of graphics)
    icon_counter = 1
    claimed_graphic_ids: set[int] = set()
    enriched_lines: list[dict[str, Any]] = []

    for ml in merged_lines:
        available_graphics = [
            g for idx_g, g in enumerate(all_small_graphics) if idx_g not in claimed_graphic_ids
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
        enriched_lines.append(ml)

    if not enriched_lines:
        return []

    # Step 4: Group lines belonging to the same column/paragraph block (robust to multi-column Y interleaving,
    # dot-leader index/TOC rows, and text wrapping around floating cards/illustrations)
    enriched_lines.sort(key=lambda r: (r["orig_block"], r["bbox"].y, r["bbox"].x))
    grouped_blocks: list[dict[str, Any]] = []

    for ln in enriched_lines:
        starts_new_bullet = bool(BULLET_START_RE.match(ln["text"]))
        is_dot_leader_ln = bool(DOT_LEADER_LINE_RE.search(ln["text"]))
        matched_grp: dict[str, Any] | None = None

        if not starts_new_bullet and not is_dot_leader_ln:
            for cand_grp in reversed(grouped_blocks):
                if cand_grp["orig_block"] != ln["orig_block"]:
                    break
                prev_ln = cand_grp["lines"][-1]
                if DOT_LEADER_LINE_RE.search(prev_ln["text"]):
                    continue
                v_gap = ln["bbox"].y - prev_ln["bbox"].y1
                same_style = (
                    abs(ln["font_size_pt"] - prev_ln["font_size_pt"]) <= 0.8
                    and ln["is_bold"] == prev_ln["is_bold"]
                    and ln["color_hex"] == prev_ln["color_hex"]
                    and abs(ln["rotation_deg"] - prev_ln["rotation_deg"]) <= 0.5
                    and abs(ln["rotation_deg"]) <= 1.0
                )
                horiz_overlap = (
                    min(ln["bbox"].x1, cand_grp["bbox"].x1) - max(ln["bbox"].x, cand_grp["bbox"].x)
                ) > 4.0
                tight_leading = -2.5 <= v_gap <= max(prev_ln["font_size_pt"] * 0.72, 6.0)
                if not (same_style and horiz_overlap and tight_leading):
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

                # Split paragraphs that wrap around floating cards/illustrations instead of forming an L-shaped collision box
                left_jump = abs(ln["bbox"].x - prev_ln["bbox"].x)
                if left_jump >= max(24.0, prev_ln["font_size_pt"] * 2.2):
                    continue

                grp_max_x1 = max(l["bbox"].x1 for l in cand_grp["lines"])
                if len(cand_grp["lines"]) >= 2 and (ln["bbox"].x1 - grp_max_x1) >= 30.0:
                    continue

                if obstacle_rects:
                    cand_union = _union_bbox(cand_grp["bbox"], ln["bbox"])
                    hits_new_obstacle = False
                    for obs in obstacle_rects:
                        u_ov = _intersection_area(cand_union, obs)
                        if u_ov > 80.0:
                            base_ov = max(
                                _intersection_area(cand_grp["bbox"], obs),
                                _intersection_area(ln["bbox"], obs),
                            )
                            if u_ov > base_ov + 80.0:
                                hits_new_obstacle = True
                                break
                    if hits_new_obstacle:
                        continue

                matched_grp = cand_grp
                break

        if matched_grp is not None:
            matched_grp["lines"].append(ln)
            matched_grp["bbox"] = _union_bbox(matched_grp["bbox"], ln["bbox"])
        else:
            grouped_blocks.append(
                {
                    "orig_block": ln["orig_block"],
                    "lines": [ln],
                    "bbox": ln["bbox"],
                }
            )

    # Step 5: Materialize block attributes (text join, column-aware alignment, halo detection)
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

        # Infer text alignment first (also guides multi-line credit joins)
        alignment = "left"
        if len(lines) >= 2:
            lefts = [l["bbox"].x for l in lines]
            rights = [l["bbox"].x1 for l in lines]
            centers = [(l["bbox"].x + l["bbox"].x1) * 0.5 for l in lines]
            left_spread = max(lefts) - min(lefts)
            center_spread = max(centers) - min(centers)
            right_spread = max(rights) - min(rights)
            is_bullet_or_num = bool(BULLET_START_RE.match(lines[0]["text"]))
            if not is_bullet_or_num and center_spread <= 3.0 and left_spread > 4.0:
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

        # Join wrapped lines cleanly (de-hyphenating end-of-line word splits when lowercase continues)
        joined = lines[0]["text"]
        all_icons: list[InlineIconRef] = list(lines[0]["inline_icons"])
        for nxt_ln in lines[1:]:
            nxt_txt = nxt_ln["text"]
            if (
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

        needs_halo = _sample_dark_bg_needs_halo(page_rgb, bbox, first["text_rgb"])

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
            }
        )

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
    median_size = sizes[len(sizes) // 2] if sizes else 10.0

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

        # 1. Explicit glossary KEEP_ORIGINAL short entry -> CARD_NAME
        if folded in glossary_keep_set and len(txt.split()) <= 6:
            blk["category"] = "CARD_NAME"
            continue

        # 2. Heading check
        is_large_heading = (
            (blk["font_size_pt"] >= median_size * 1.22 and (blk["is_bold"] or blk["font_size_pt"] >= 13.5))
            and len(txt) <= 95
        ) or (txt.isupper() and blk["is_bold"] and 3 <= len(txt) <= 55 and bbox.y < 120.0)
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
            p0_dict = doc[0].get_text("dict")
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

        for page_idx in range(processed_pages):
            page = doc[page_idx]
            page_num = page_idx + 1
            width_pt = float(page.rect.width)
            height_pt = float(page.rect.height)
            rotation = int(page.rotation)
            is_spread = width_pt > height_pt * 1.15

            p_dict = page.get_text("dict")
            t_blocks = p_dict.get("blocks", [])
            image_rects, drawing_rects = _collect_image_and_drawing_rects(page)
            page_kind = _classify_page_kind(page, t_blocks, image_rects)
            mockup_zones = find_protected_mockup_zones(page, t_blocks, image_rects, drawing_rects)

            page_infos.append(
                PageInfo(
                    page_number=page_num,
                    width_pt=round(width_pt, 2),
                    height_pt=round(height_pt, 2),
                    rotation=rotation,
                    page_kind=page_kind,
                    is_spread=is_spread,
                    protected_mockup_zones=mockup_zones,
                )
            )

            # Render lightweight 72-DPI RGB snapshot once per page for dark-background stroke halo sampling
            pix = page.get_pixmap(matrix=fitz.Matrix(1.0, 1.0), alpha=False)
            page_rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)

            logical_blocks = _extract_page_logical_blocks(
                page=page,
                page_num=page_num,
                text_blocks=t_blocks,
                mockup_zones=mockup_zones,
                assets_dir=assets_dir,
                page_rgb=page_rgb,
                image_rects=image_rects,
            )

            if not logical_blocks and page_kind == "SCAN":
                logical_blocks = _try_ocr_scan_page(page, page_num, mockup_zones, page_rgb)

            _assign_block_categories(
                page_blocks=logical_blocks,
                page_width=width_pt,
                doc_type=doc_type,
                pdf_stem=input_pdf.stem,
                glossary=active_glossary,
            )

            for blk in logical_blocks:
                raw_page_records.append((page_num, blk))
    finally:
        doc.close()

    # Deduplicate strings into deterministic str_id (S0001..SNNNN) & classify Entity Guard auto-locks
    dedup_key_to_str_id: dict[tuple[str, bool], str] = {}
    unique_rows: list[dict[str, Any]] = []
    all_records: list[TextBlockRecord] = []
    per_page_counter: Counter[int] = Counter()

    for page_num, blk in raw_page_records:
        per_page_counter[page_num] += 1
        block_id = f"P{page_num:02d}_B{per_page_counter[page_num]:03d}"
        src_text = blk["text"]
        category = blk["category"]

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
        if not old_batch.stem.endswith("_vi"):
            old_batch.unlink(missing_ok=True)

    unlocked_rows = [r for r in unique_rows if not r["auto_locked"]]
    effective_batch_size = max(1, int(batch_size))
    total_batches = 0
    for start in range(0, len(unlocked_rows), effective_batch_size):
        total_batches += 1
        chunk = unlocked_rows[start : start + effective_batch_size]
        batch_lines = ["str_id\tcategory\tsource_text\n"]
        for r in chunk:
            batch_lines.append(
                f"{r['str_id']}\t{r['category']}\t{_escape_tsv_field(r['source_text'])}\n"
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
    }


extract_pdf_to_workspace = extract_pdf


def merge_batch_tsv(ws_dir: Path, batch_vi_file: Path) -> int:
    """Merge translated str_id<TAB>target_vi lines into translations_map.json and update JobState."""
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
        if len(parts) >= 3 and parts[1].strip().upper() in KNOWN_CATEGORIES:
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
