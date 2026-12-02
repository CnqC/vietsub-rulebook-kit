from __future__ import annotations

import io
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np
import pymupdf as fitz
from PIL import Image

from vietsub_kit.models import BBoxPt, InlineIconRef, JobState, PageInfo, TextBlockRecord
from vietsub_kit.visual_qa import (
    audit_page_visual_layout,
    compute_qa_cache_fingerprint,
    has_vietnamese_diacritic,
    is_bbox_protected,
    save_flagged_comparison_webp,
)
from vietsub_kit.workspace import get_bundled_root, save_job_state

ICON_TOKEN_RE = re.compile(r"(\[ICON_[A-Za-z0-9_.-]+\])")
DOT_LEADER_SPLIT_RE = re.compile(r"^(.*?\S)\s*(?:\.\s*){3,}(\S.*)$")
TOC_PREFIX_RE = re.compile(r"^\s*\d{1,2}\.\s*")
TOC_DOTS_AND_PAGE_END_RE = re.compile(r"(?:\.\s*){2,}\s*(\d+(?:\s*[,–\-]\s*\d+)*)\s*$")
TOC_SPACE_PAGE_END_RE = re.compile(r"\s+(\d+(?:\s*[,–\-]\s*\d+)*)\s*$")
TOC_TRAILING_DOTS_RE = re.compile(r"\s*(?:\.\s*){2,}$")
AUTO_FIT_SCALES: tuple[float, ...] = (1.00, 0.96, 0.92, 0.88, 0.84)
BANDED_FIT_SCALES: tuple[float, ...] = (1.00, 0.96, 0.92, 0.88, 0.84, 0.80)
TOC_FIT_SCALES: tuple[float, ...] = (1.00, 0.96, 0.92, 0.88, 0.84, 0.78, 0.72)
LINE_HEIGHT_RATIO = 1.24
WRAP_WIDTH_SLACK = 1.04
HEIGHT_FIT_SLACK = 1.04


@dataclass
class LayoutAtom:
    kind: str  # "word" | "icon"
    value: str
    space_before: bool
    width_pt: float
    height_pt: float
    icon_ref: InlineIconRef | None = None


@dataclass
class WrappedLine:
    atoms: list[LayoutAtom]
    width_pt: float
    is_paragraph_end: bool
    x_left: float = 0.0
    slot_width: float = 0.0


def _parse_hex_color(hex_str: str, fallback: tuple[float, float, float] = (0.1, 0.1, 0.1)) -> tuple[float, float, float]:
    raw = (hex_str or "").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6:
        return fallback
    try:
        r = int(raw[0:2], 16) / 255.0
        g = int(raw[2:4], 16) / 255.0
        b = int(raw[4:6], 16) / 255.0
        return (r, g, b)
    except ValueError:
        return fallback


def _parse_hex_rgb255(hex_str: str, fallback: tuple[int, int, int] = (0, 0, 0)) -> tuple[int, int, int]:
    r, g, b = _parse_hex_color(hex_str, (fallback[0] / 255.0, fallback[1] / 255.0, fallback[2] / 255.0))
    return (int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))


class FontRegistry:
    """Loads and caches bundled OFL Vietnamese-complete TTF fonts (single-family default)."""

    CORE_SINGLE_FAMILY_FILES = {
        "sans_regular": "BeVietnamPro-Regular.ttf",
        "sans_bold": "BeVietnamPro-Bold.ttf",
        "sans_italic": "BeVietnamPro-Italic.ttf",
        "sans_bold_italic": "BeVietnamPro-BoldItalic.ttf",
    }

    OPTIONAL_FONT_FILES = {
        "serif_regular": "Lora-Regular.ttf",
        "serif_italic": "Lora-Italic.ttf",
        "display_bold": "Oswald-Bold.ttf",
    }

    FONT_FILES = {
        **CORE_SINGLE_FAMILY_FILES,
        **OPTIONAL_FONT_FILES,
    }

    def __init__(self, fonts_dir: Path, font_family: str = "bevietnam") -> None:
        self.fonts_dir = Path(fonts_dir)
        self.fallback_dir = get_bundled_root() / "fonts"
        self.font_family = (font_family or "bevietnam").strip().lower()
        self._paths: dict[str, Path] = {}
        self._fonts: dict[str, fitz.Font] = {}

        for key, filename in self.CORE_SINGLE_FAMILY_FILES.items():
            candidate = self.fonts_dir / filename
            if not candidate.exists():
                candidate = self.fallback_dir / filename
            if not candidate.exists():
                raise FileNotFoundError(f"Bundled Vietnamese font missing: {filename} (searched {self.fonts_dir})")
            self._paths[key] = candidate
            self._fonts[key] = fitz.Font(fontfile=str(candidate))

        for key, filename in self.OPTIONAL_FONT_FILES.items():
            candidate = self.fonts_dir / filename
            if not candidate.exists():
                candidate = self.fallback_dir / filename
            if candidate.exists():
                self._paths[key] = candidate

    def select_key(self, block: TextBlockRecord, target_text: str) -> str:
        """Select weight/slant strictly within one unified font family across the entire rulebook."""
        fname_low = (block.font_name or "").lower()
        is_heavy_hint = any(kw in fname_low for kw in ("black", "heavy", "demi", "semibold", "extrabold"))
        eff_bold = bool(block.is_bold or is_heavy_hint)
        eff_italic = bool(block.is_italic)

        if self.font_family == "serif" and "serif_regular" in self._paths:
            if eff_italic and "serif_italic" in self._paths:
                return "serif_italic"
            return "serif_regular"

        # Default v1.3 single-family engine: 100% Be Vietnam Pro across Regular / Bold / Italic / BoldItalic
        if eff_bold and eff_italic:
            return "sans_bold_italic"
        if eff_bold:
            return "sans_bold"
        if eff_italic:
            return "sans_italic"
        return "sans_regular"

    def get_font(self, key: str) -> fitz.Font:
        if key not in self._fonts and key in self._paths:
            self._fonts[key] = fitz.Font(fontfile=str(self._paths[key]))
        return self._fonts[key]

    def get_path(self, key: str) -> Path:
        return self._paths[key]

    def register_on_page(self, page: fitz.Page, key: str) -> str:
        alias = f"VS_{key}"
        page.insert_font(fontname=alias, fontfile=str(self._paths[key]))
        return alias


def _color_luminance(rgb255: tuple[int, int, int]) -> float:
    return 0.299 * rgb255[0] + 0.587 * rgb255[1] + 0.114 * rgb255[2]


def _compute_banner_vertical_center(
    cleaned_page: fitz.Page | None,
    bbox: BBoxPt,
    color_hex: str,
    font_size_pt: float,
) -> tuple[float, float, float] | None:
    """Detect the enclosing dark/colored ribbon bar behind a 1-line light heading on cleaned_page.

    Returns (ribbon_y0, ribbon_y1, ribbon_center_y) in PDF points, or None if no bounded ribbon exists.
    """
    if cleaned_page is None:
        return None
    fg_rgb = _parse_hex_rgb255(color_hex, (26, 26, 26))
    fg_lum = _color_luminance(fg_rgb)
    if fg_lum < 185.0:
        return None

    pr = cleaned_page.rect
    pad_y = max(16.0, min(28.0, font_size_pt * 1.8))
    sx0 = max(float(pr.x0), bbox.x + 1.0)
    sx1 = min(float(pr.x1), max(sx0 + 12.0, min(bbox.x1 - 1.0, bbox.x + 90.0)))
    sy0 = max(float(pr.y0), bbox.y - pad_y)
    sy1 = min(float(pr.y1), bbox.y1 + pad_y)
    if sx1 - sx0 < 6.0 or sy1 - sy0 < font_size_pt * 1.2:
        return None

    scale = 2.0
    clip = fitz.Rect(sx0, sy0, sx1, sy1)
    try:
        pix = cleaned_page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False)
    except Exception:
        return None
    if pix.width < 4 or pix.height < 6:
        return None

    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).astype(np.float32)
    row_med = np.median(arr, axis=1)  # shape (H, 3)

    # Sample reference ribbon color near vertical middle of the text bbox
    mid_pt = bbox.y + bbox.height * 0.55
    mid_row = int(round((mid_pt - sy0) * scale))
    mid_row = max(1, min(pix.height - 2, mid_row))
    band_lo = max(0, mid_row - 2)
    band_hi = min(pix.height, mid_row + 3)
    ref_rgb = np.median(row_med[band_lo:band_hi], axis=0)
    ref_lum = float(0.299 * ref_rgb[0] + 0.587 * ref_rgb[1] + 0.114 * ref_rgb[2])

    # Must actually sit on a darker ribbon bar contrasting with the light heading text
    if ref_lum > 165.0 or (fg_lum - ref_lum) < 55.0:
        return None

    row_dist = np.linalg.norm(row_med - ref_rgb.reshape(1, 3), axis=1)
    tol = 28.0

    top_row = mid_row
    while top_row > 0 and row_dist[top_row - 1] <= tol:
        top_row -= 1

    bot_row = mid_row
    while bot_row < pix.height - 1 and row_dist[bot_row + 1] <= tol:
        bot_row += 1

    # Require BOTH top & bottom ribbon edges clearly bounded inside our search window
    # (allow flush-to-page-edge only on one side, never extending past the search window into a tall dark panel)
    unbounded_top = (top_row <= 1) and (sy0 > float(pr.y0) + 1.0)
    unbounded_bot = (bot_row >= pix.height - 2) and (sy1 < float(pr.y1) - 1.0)
    if unbounded_top or unbounded_bot or (top_row <= 1 and bot_row >= pix.height - 2):
        return None

    ribbon_y0 = sy0 + (top_row / scale)
    ribbon_y1 = sy0 + ((bot_row + 1) / scale)
    ribbon_h = ribbon_y1 - ribbon_y0
    if not (font_size_pt * 1.15 <= ribbon_h <= max(46.0, font_size_pt * 3.4)):
        return None
    return (ribbon_y0, ribbon_y1, (ribbon_y0 + ribbon_y1) * 0.5)


def _resolve_icon_asset_path(ws_dir: Path, icon_ref: InlineIconRef) -> Path | None:
    rel = Path(icon_ref.asset_rel_path)
    candidates = [
        ws_dir / rel,
        ws_dir / "assets" / rel.name,
        rel if rel.is_absolute() else ws_dir / rel,
    ]
    for c in candidates:
        if c.exists() and c.is_file():
            return c
    return None


def _is_protected(bbox: BBoxPt, protected_zones: list[BBoxPt]) -> bool:
    return is_bbox_protected(bbox, protected_zones)


def _bbox_intersection_area(a: BBoxPt, b: BBoxPt) -> float:
    ix0 = max(a.x, b.x)
    iy0 = max(a.y, b.y)
    ix1 = min(a.x1, b.x1)
    iy1 = min(a.y1, b.y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def _bbox_overlap_ratio(a: BBoxPt, b: BBoxPt) -> float:
    denom = max(1.0, a.area())
    return _bbox_intersection_area(a, b) / denom


def _filter_block_line_obstacles(
    block: TextBlockRecord,
    graphic_obstacles: list[BBoxPt],
) -> list[BBoxPt]:
    """Return graphic obstacles that this block's original text did NOT sit on top of."""
    if not graphic_obstacles:
        return []

    inline_icon_rects = [ic.orig_bbox_pt for ic in block.inline_icons]
    filtered: list[BBoxPt] = []
    for obs in graphic_obstacles:
        if obs.width < 4.0 or obs.height < 4.0:
            continue
        # Never carve around inline icons belonging to this block (they are reflowed)
        if any(
            _bbox_intersection_area(obs, icr) >= 0.50 * min(max(1.0, obs.area()), max(1.0, icr.area()))
            for icr in inline_icon_rects
        ):
            continue

        if block.orig_line_rects:
            orig_hit = False
            for olr in block.orig_line_rects:
                inter = _bbox_intersection_area(olr, obs)
                if inter > 12.0 and inter >= 0.20 * min(max(1.0, olr.area()), max(1.0, obs.area())):
                    orig_hit = True
                    break
            if not orig_hit:
                filtered.append(obs)
        else:
            # Without orig_line_rects, only treat obstacles outside the original bbox as hard barriers
            if not obs.intersects(block.bbox_pt):
                filtered.append(obs)
    return filtered


def _resolve_line_x_interval(
    y_top: float,
    line_h: float,
    eff_x: float,
    eff_w: float,
    flow_bands: list[BBoxPt],
    line_obstacles: list[BBoxPt],
) -> tuple[float, float]:
    """Compute safe horizontal [x0, x1] interval for a line at y_top..y_top+line_h,
    respecting non-rectangular flow_bands and subtracting graphic obstacles."""
    lx0 = eff_x
    lx1 = eff_x + eff_w

    # Step A: Intersect active flow_bands covering this line's vertical ink span
    if flow_bands:
        pad = min(2.0, line_h * 0.15)
        y_a = y_top + pad
        y_b = max(y_a + 0.5, y_top + line_h - pad)
        overlapping = [b for b in flow_bands if b.y1 > y_a and b.y < y_b]
        if overlapping:
            cand_x0 = max(b.x for b in overlapping)
            cand_x1 = min(b.x1 for b in overlapping)
            if cand_x1 - cand_x0 >= 25.0:
                lx0, lx1 = cand_x0, cand_x1
            else:
                best = max(overlapping, key=lambda b: min(b.y1, y_top + line_h) - max(b.y, y_top))
                lx0, lx1 = best.x, best.x1
        elif y_top >= flow_bands[-1].y1 - pad:
            lx0, lx1 = flow_bands[-1].x, flow_bands[-1].x1
        elif y_top + line_h <= flow_bands[0].y + pad:
            lx0, lx1 = flow_bands[0].x, flow_bands[0].x1
        else:
            mid_y = y_top + line_h * 0.5
            nearest = min(flow_bands, key=lambda b: min(abs(mid_y - b.y), abs(mid_y - b.y1)))
            lx0, lx1 = nearest.x, nearest.x1

    # Step B: Subtract any forbidden graphic obstacles intersecting this line's vertical span
    for obs in line_obstacles:
        if obs.y1 <= y_top + 1.0 or obs.y >= y_top + line_h - 1.0:
            continue
        if obs.x1 <= lx0 or obs.x >= lx1:
            continue
        left_x0, left_x1 = lx0, obs.x - 3.0
        right_x0, right_x1 = obs.x1 + 3.0, lx1
        left_w = left_x1 - left_x0
        right_w = right_x1 - right_x0
        if left_w >= right_w and left_w >= 24.0:
            lx0, lx1 = left_x0, left_x1
        elif right_w > left_w and right_w >= 24.0:
            lx0, lx1 = right_x0, right_x1

    return lx0, lx1


def _infer_page_columns(page_blocks: list[TextBlockRecord], page_w: float) -> list[tuple[float, float]]:
    """Infer body text column (left_x, right_x) intervals from multi-line paragraphs on the page."""
    cols: list[tuple[float, float]] = []
    for blk in page_blocks:
        bb = blk.bbox_pt
        if abs(blk.rotation_deg) > 1.0:
            continue
        if bb.height > blk.font_size_pt * 1.8 and bb.width >= page_w * 0.25:
            merged = False
            for idx, (cl, cr) in enumerate(cols):
                if abs(bb.x - cl) <= 22.0 and abs(bb.x1 - cr) <= 28.0:
                    cols[idx] = (min(cl, bb.x), max(cr, bb.x1))
                    merged = True
                    break
            if not merged:
                cols.append((bb.x, bb.x1))
    cols.sort(key=lambda c: c[0])
    return cols


def _compute_safe_single_line_bounds(
    block: TextBlockRecord,
    target_text: str,
    align: str,
    font: fitz.Font,
    icon_lookup: dict[str, InlineIconRef],
    page_w: float,
    page_blocks: list[TextBlockRecord],
    protected_zones: list[BBoxPt],
    body_cols: list[tuple[float, float]],
    graphic_obstacles: list[BBoxPt] | None = None,
    border_segments: list[BBoxPt] | None = None,
) -> tuple[float, float, str]:
    """Safely expand tight single-line English bboxes (condensed headings, bullets, dates, page numbers)
    into available column whitespace without colliding with adjacent blocks, graphics, borders, or mockup zones."""
    bb = block.bbox_pt
    orig_x, orig_w = bb.x, bb.width

    if abs(block.rotation_deg) > 1.0 or "\n" in target_text:
        return orig_x, orig_w, align
    if bb.height > block.font_size_pt * 1.65:
        return orig_x, orig_w, align

    # Measure required single-line width at optical base font size (scale=1.0)
    base_fs = block.optical_font_size_pt if block.optical_font_size_pt > 0.0 else block.font_size_pt
    atoms = _tokenize_paragraph(target_text.strip(), font, base_fs, 1.0, icon_lookup)
    space_w = float(font.text_length(" ", fontsize=base_fs))
    needed_w = 0.0
    for idx_a, a in enumerate(atoms):
        needed_w += (space_w if (idx_a > 0 and a.space_before) else 0.0) + a.width_pt

    if needed_w <= orig_w * WRAP_WIDTH_SLACK:
        return orig_x, orig_w, align

    margin_x = max(14.0, min(27.0, page_w * 0.04))
    safe_left = margin_x
    safe_right = page_w - margin_x
    blk_cx = orig_x + orig_w * 0.5

    # Constrain within the containing body column (unless the block spans across columns / page center)
    col_bounds: tuple[float, float] | None = None
    for cl, cr in body_cols:
        if orig_x >= cl - 14.0 and bb.x1 <= cr + 14.0 and (cl - 10.0) <= blk_cx <= (cr + 10.0):
            col_bounds = (cl, cr)
            break

    if col_bounds is not None:
        safe_left = max(safe_left, col_bounds[0] - 4.0)
        safe_right = min(safe_right, col_bounds[1] + 8.0)

    # Clip tightly against any same-row text block, protected mockup zone, graphic obstacle, or vertical border
    row_y0 = bb.y - 2.0
    row_y1 = bb.y1 + 2.0
    obstacles: list[BBoxPt] = [
        ob.bbox_pt for ob in page_blocks if ob.block_id != block.block_id
    ] + list(protected_zones)

    for obs in obstacles:
        if obs.y1 <= row_y0 or obs.y >= row_y1:
            continue
        if obs.x >= bb.x1 - 2.0:
            safe_right = min(safe_right, obs.x - 4.0)
        elif obs.x1 <= orig_x + 2.0:
            safe_left = max(safe_left, obs.x1 + 4.0)

    for gobs in graphic_obstacles or []:
        if gobs.contains(bb, tolerance=2.0) or _bbox_overlap_ratio(bb, gobs) >= 0.25:
            continue
        if gobs.y1 <= row_y0 or gobs.y >= row_y1:
            continue
        if gobs.x >= bb.x1 - 2.0:
            safe_right = min(safe_right, gobs.x - 4.0)
        elif gobs.x1 <= orig_x + 2.0:
            safe_left = max(safe_left, gobs.x1 + 4.0)

    for seg in border_segments or []:
        if seg.width > 4.0 or seg.height < 12.0:
            continue
        if seg.y1 <= row_y0 or seg.y >= row_y1:
            continue
        if seg.x >= bb.x1 - 1.5:
            safe_right = min(safe_right, seg.x - 3.0)
        elif seg.x1 <= orig_x + 1.5:
            safe_left = max(safe_left, seg.x1 + 3.0)

    # Detect column-centered headings whose original alignment fell back to left
    eff_align = align
    if eff_align == "left" and (block.font_size_pt >= 12.0 or block.category.upper() == "HEADING"):
        if col_bounds is not None:
            col_cx = (col_bounds[0] + col_bounds[1]) * 0.5
            if orig_x >= col_bounds[0] + 16.0 and abs(blk_cx - col_cx) <= 14.0:
                eff_align = "center"
        elif (
            orig_x > page_w * 0.12
            and abs(blk_cx - page_w * 0.5) <= page_w * 0.06
            and (blk_cx - safe_left) >= (safe_right - blk_cx) * 0.6
        ):
            eff_align = "center"

    desired_w = needed_w + 6.0

    if eff_align == "center":
        half_avail = max(orig_w * 0.5, min(blk_cx - safe_left, safe_right - blk_cx))
        max_sym_w = half_avail * 2.0
        new_w = max(orig_w, min(desired_w, max_sym_w))
        new_x = blk_cx - new_w * 0.5
        return new_x, new_w, "center"

    is_right_margin_pagenum = orig_x > page_w * 0.85 and len(target_text.strip()) <= 4
    if eff_align == "right" or is_right_margin_pagenum:
        max_w = max(orig_w, bb.x1 - safe_left)
        new_w = max(orig_w, min(desired_w, max_w))
        new_x = bb.x1 - new_w
        return new_x, new_w, eff_align

    # Default left-aligned: expand rightward into free column space
    max_w = max(orig_w, safe_right - orig_x)
    new_w = max(orig_w, min(desired_w, max_w))
    return orig_x, new_w, eff_align


def _tokenize_paragraph(
    para_text: str,
    font: fitz.Font,
    fontsize: float,
    icon_scale: float,
    icon_lookup: dict[str, InlineIconRef],
) -> list[LayoutAtom]:
    atoms: list[LayoutAtom] = []
    chunks = para_text.split()
    for chunk_idx, chunk in enumerate(chunks):
        subparts = [sp for sp in ICON_TOKEN_RE.split(chunk) if sp]
        for sub_idx, part in enumerate(subparts):
            space_before = chunk_idx > 0 and sub_idx == 0
            if ICON_TOKEN_RE.fullmatch(part):
                ref = icon_lookup.get(part)
                if ref is not None:
                    iw = max(4.0, ref.width_pt * icon_scale)
                    ih = max(4.0, ref.height_pt * icon_scale)
                else:
                    iw = fontsize * 0.95
                    ih = fontsize * 0.95
                atoms.append(
                    LayoutAtom(
                        kind="icon",
                        value=part,
                        space_before=space_before,
                        width_pt=iw,
                        height_pt=ih,
                        icon_ref=ref,
                    )
                )
            else:
                w_pt = float(font.text_length(part, fontsize=fontsize))
                atoms.append(
                    LayoutAtom(
                        kind="word",
                        value=part,
                        space_before=space_before,
                        width_pt=w_pt,
                        height_pt=fontsize,
                        icon_ref=None,
                    )
                )
    return atoms


def _gap_before_atom(prev_atom: LayoutAtom | None, curr_atom: LayoutAtom, space_w: float) -> float:
    if prev_atom is None:
        return 0.0
    icon_pad = 0.0
    if prev_atom.kind == "icon" or curr_atom.kind == "icon":
        max_iw = max(
            prev_atom.width_pt if prev_atom.kind == "icon" else 0.0,
            curr_atom.width_pt if curr_atom.kind == "icon" else 0.0,
        )
        # Large callout badges ([A]..[H], >= 18pt) often carry drop-shadow margins beyond their core box
        icon_pad = max(4.8, max_iw * 0.24) if max_iw >= 18.0 else 1.3
    if curr_atom.space_before:
        return space_w + icon_pad
    return icon_pad


def _wrap_text_and_icons(
    target_text: str,
    font: fitz.Font,
    fontsize: float,
    max_line_width: float,
    icon_scale: float,
    icon_lookup: dict[str, InlineIconRef],
    line_bounds_fn: Callable[[int, float], tuple[float, float]] | None = None,
    default_x_left: float = 0.0,
    default_slot_width: float | None = None,
) -> tuple[list[WrappedLine], bool]:
    """Wrap Unicode words and [ICON_...] tokens into lines, optionally per-line banded bounds,
    returning (lines, has_horizontal_overflow)."""
    space_w = float(font.text_length(" ", fontsize=fontsize))
    lines: list[WrappedLine] = []
    horiz_overflow = False
    base_slot_w = default_slot_width if default_slot_width is not None else (max_line_width / WRAP_WIDTH_SLACK)

    def _bounds_for(line_idx: int) -> tuple[float, float, float]:
        if line_bounds_fn is not None:
            lx0, lx1 = line_bounds_fn(line_idx, fontsize)
            sw = max(8.0, lx1 - lx0)
            return lx0, sw, sw * WRAP_WIDTH_SLACK
        return default_x_left, base_slot_w, max_line_width

    paragraphs = target_text.replace("\r\n", "\n").split("\n")
    for para in paragraphs:
        stripped = para.strip()
        if not stripped:
            lx0, sw, _ = _bounds_for(len(lines))
            lines.append(WrappedLine(atoms=[], width_pt=0.0, is_paragraph_end=True, x_left=lx0, slot_width=sw))
            continue

        atoms = _tokenize_paragraph(stripped, font, fontsize, icon_scale, icon_lookup)
        if not atoms:
            lx0, sw, _ = _bounds_for(len(lines))
            lines.append(WrappedLine(atoms=[], width_pt=0.0, is_paragraph_end=True, x_left=lx0, slot_width=sw))
            continue

        curr_x0, curr_slot_w, curr_max_w = _bounds_for(len(lines))
        curr_atoms: list[LayoutAtom] = []
        curr_w = 0.0

        for atom in atoms:
            if not curr_atoms:
                if atom.width_pt > curr_max_w:
                    horiz_overflow = True
                curr_atoms.append(atom)
                curr_w = atom.width_pt
                continue

            gap = _gap_before_atom(curr_atoms[-1], atom, space_w)
            if curr_w + gap + atom.width_pt <= curr_max_w:
                curr_atoms.append(atom)
                curr_w += gap + atom.width_pt
            else:
                lines.append(
                    WrappedLine(
                        atoms=curr_atoms,
                        width_pt=curr_w,
                        is_paragraph_end=False,
                        x_left=curr_x0,
                        slot_width=curr_slot_w,
                    )
                )
                curr_x0, curr_slot_w, curr_max_w = _bounds_for(len(lines))
                if atom.width_pt > curr_max_w:
                    horiz_overflow = True
                curr_atoms = [atom]
                curr_w = atom.width_pt

        if curr_atoms:
            lines.append(
                WrappedLine(
                    atoms=curr_atoms,
                    width_pt=curr_w,
                    is_paragraph_end=True,
                    x_left=curr_x0,
                    slot_width=curr_slot_w,
                )
            )

    return lines, horiz_overflow


def _compute_wrapped_height(
    lines: list[WrappedLine],
    fontsize: float,
    line_height: float | None = None,
) -> float:
    if not lines:
        return 0.0
    eff_lh = line_height if (line_height is not None and line_height > 0.0) else (fontsize * LINE_HEIGHT_RATIO)
    max_icon_first = max((a.height_pt for a in lines[0].atoms if a.kind == "icon"), default=0.0)
    if len(lines) == 1:
        return max(fontsize * 1.15, max_icon_first)
    max_icon_last = max((a.height_pt for a in lines[-1].atoms if a.kind == "icon"), default=0.0)
    return max(max_icon_first, (len(lines) - 1) * eff_lh + max(fontsize * 1.18, max_icon_last))


def _resolve_line_height(block: TextBlockRecord, fs: float, base_fs: float) -> float:
    """Use the original PDF's measured line_pitch_pt when available, bounded safely for Vietnamese diacritics."""
    if block.line_pitch_pt > 0.0 and base_fs > 0.0:
        scaled_pitch = block.line_pitch_pt * (fs / base_fs)
        return max(fs * 1.12, min(fs * 1.75, scaled_pitch))
    return fs * LINE_HEIGHT_RATIO


def _draw_stroke_halo_backdrop(
    page: fitz.Page,
    word_placements: list[tuple[float, float, str]],
    font: fitz.Font,
    fontsize: float,
    stroke_hex: str,
    morph: tuple[fitz.Point, fitz.Matrix] | None,
    approx_rect: fitz.Rect,
) -> None:
    if not word_placements:
        return

    clip = fitz.Rect(
        approx_rect.x0 - 5.0,
        approx_rect.y0 - 5.0,
        approx_rect.x1 + 5.0,
        approx_rect.y1 + 5.0,
    ) & page.rect
    if clip.is_empty or clip.width < 2.0 or clip.height < 2.0:
        return

    scratch = fitz.open()
    try:
        sp = scratch.new_page(width=page.rect.width, height=page.rect.height)
        tw = fitz.TextWriter(sp.rect)
        for wx, wy, wtxt in word_placements:
            tw.append((wx, wy), wtxt, font=font, fontsize=fontsize)
        if morph is not None:
            tw.write_text(sp, color=(1.0, 1.0, 1.0), morph=morph)
        else:
            tw.write_text(sp, color=(1.0, 1.0, 1.0))

        pix = sp.get_pixmap(dpi=300, clip=clip, alpha=True)
        if pix.width < 2 or pix.height < 2:
            return
        rgba = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 4)
        alpha = rgba[:, :, 3]
        if int(np.max(alpha)) == 0:
            return

        ksize = 5 if fontsize >= 14.0 else 3
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
        dilated = cv2.dilate(alpha, kernel, iterations=1)
        soft_alpha = cv2.GaussianBlur(dilated, (3, 3), 0.75)
        halo_alpha = np.clip(soft_alpha.astype(np.float32) * 0.48, 0, 255).astype(np.uint8)

        sr, sg, sb = _parse_hex_rgb255(stroke_hex, (0, 0, 0))
        out_rgba = np.zeros((pix.height, pix.width, 4), dtype=np.uint8)
        out_rgba[:, :, 0] = sr
        out_rgba[:, :, 1] = sg
        out_rgba[:, :, 2] = sb
        out_rgba[:, :, 3] = halo_alpha

        buf = io.BytesIO()
        Image.fromarray(out_rgba, mode="RGBA").save(buf, format="PNG", optimize=True)
        page.insert_image(clip, stream=buf.getvalue(), overlay=True)
    finally:
        scratch.close()


def _parse_toc_target(target_text: str, toc: dict[str, Any]) -> tuple[str, str, str]:
    """Split translated TOC text into clean (prefix_out, label_vi, page_out) anchored on toc_structure."""
    raw_prefix = str(toc.get("prefix") or "").strip()
    raw_page = str(toc.get("page_num") or "").strip()

    work = " ".join(target_text.replace("\r\n", "\n").split()).strip()

    if raw_prefix:
        m_pref = re.match(r"^\s*" + re.escape(raw_prefix) + r"\s*", work, flags=re.IGNORECASE)
        if m_pref is not None:
            work = work[m_pref.end() :].strip()
        elif TOC_PREFIX_RE.match(work):
            work = TOC_PREFIX_RE.sub("", work, count=1).strip()
        prefix_out = raw_prefix
    else:
        prefix_out = ""

    page_out = raw_page
    m_dp = TOC_DOTS_AND_PAGE_END_RE.search(work)
    if m_dp is not None:
        page_out = m_dp.group(1).strip() or raw_page
        work = work[: m_dp.start()].strip()
    else:
        m_rp = (
            re.search(r"[\s\.]+" + re.escape(raw_page) + r"\s*$", work)
            if raw_page
            else None
        )
        if m_rp is not None:
            page_out = raw_page
            work = work[: m_rp.start()].strip()
        else:
            m_sp = TOC_SPACE_PAGE_END_RE.search(work)
            if m_sp is not None:
                page_out = m_sp.group(1).strip() or raw_page
                work = work[: m_sp.start()].strip()

    label_vi = TOC_TRAILING_DOTS_RE.sub("", work).strip()
    if not label_vi:
        label_vi = work.strip()

    return prefix_out, label_vi, page_out


def _render_toc_row(
    page: fitz.Page,
    block: TextBlockRecord,
    target_text: str,
    override: dict[str, Any],
    registry: FontRegistry,
    font_key: str,
    font: fitz.Font,
) -> dict[str, Any]:
    """Render a structured Table-of-Contents row onto exactly 1 crisp aligned line."""
    toc = block.toc_structure or {}
    dx_pt = float(override.get("dx_pt", 0.0))
    dy_pt = float(override.get("dy_pt", 0.0))
    user_font_scale = max(0.4, min(2.5, float(override.get("font_scale", 1.0))))

    prefix_out, label_vi, page_out = _parse_toc_target(target_text, toc)

    raw_label_x = toc.get("label_x")
    label_x = float(raw_label_x if raw_label_x is not None else block.bbox_pt.x)
    raw_prefix_x = toc.get("prefix_x")
    prefix_x = float(raw_prefix_x if raw_prefix_x is not None else label_x)
    raw_dots_x1 = toc.get("dots_x1")
    dots_x1 = float(raw_dots_x1 if raw_dots_x1 is not None else block.bbox_pt.x1)
    raw_page_x1 = toc.get("page_x1")
    page_x1 = float(raw_page_x1 if raw_page_x1 is not None else block.bbox_pt.x1)
    dot_style = str(toc.get("dot_style") or "tight").strip().lower()
    dot_unit = " ." if dot_style == "spaced" else "."

    eff_y = block.bbox_pt.y + dy_pt

    base_fs = block.optical_font_size_pt if block.optical_font_size_pt > 0.0 else block.font_size_pt
    chosen_scale = TOC_FIT_SCALES[-1]
    chosen_fs = max(4.5, base_fs * user_font_scale * chosen_scale)
    fitted = False
    chosen_geom: tuple[float, float, float, float, float, int, str] | None = None

    for scale in TOC_FIT_SCALES:
        fs = max(4.5, base_fs * user_font_scale * scale)
        w_prefix = float(font.text_length(prefix_out, fontsize=fs)) if prefix_out else 0.0
        w_label = float(font.text_length(label_vi, fontsize=fs)) if label_vi else 0.0
        w_page = float(font.text_length(page_out, fontsize=fs)) if page_out else 0.0
        w_dot = max(0.8, float(font.text_length(dot_unit, fontsize=fs)))

        eff_prefix_x = prefix_x + dx_pt
        eff_label_x = label_x + dx_pt
        if prefix_out:
            eff_label_x = max(eff_label_x, eff_prefix_x + w_prefix + 2.0)

        eff_page_x1 = page_x1 + dx_pt
        page_draw_x = eff_page_x1 - w_page
        eff_dots_x1 = min(dots_x1 + dx_pt, (page_draw_x - 4.0) if page_out else (dots_x1 + dx_pt))
        dot_start_x = eff_label_x + w_label + 2.5
        avail_dots = eff_dots_x1 - dot_start_x

        two_dots_w = float(font.text_length(dot_unit * 2, fontsize=fs))
        if avail_dots >= max(w_dot * 2.0, two_dots_w):
            n_dots = max(2, int(avail_dots // w_dot))
            dots_str = dot_unit * n_dots
            while n_dots > 2 and float(font.text_length(dots_str, fontsize=fs)) > avail_dots + 0.5:
                n_dots -= 1
                dots_str = dot_unit * n_dots
            chosen_scale = scale
            chosen_fs = fs
            fitted = True
            chosen_geom = (eff_prefix_x, eff_label_x, dot_start_x, eff_dots_x1, page_draw_x, n_dots, dots_str)
            break

        # Track fallback geometry at tightest scale
        n_fallback = max(0, int(avail_dots // w_dot)) if avail_dots >= w_dot else 0
        dots_fallback = dot_unit * n_fallback
        while n_fallback > 0 and float(font.text_length(dots_fallback, fontsize=fs)) > avail_dots + 0.5:
            n_fallback -= 1
            dots_fallback = dot_unit * n_fallback
        safe_page_draw_x = max(eff_label_x + w_label + 3.0, page_draw_x) if page_out else page_draw_x
        chosen_scale = scale
        chosen_fs = fs
        chosen_geom = (eff_prefix_x, eff_label_x, dot_start_x, eff_dots_x1, safe_page_draw_x, n_fallback, dots_fallback)

    assert chosen_geom is not None
    eff_prefix_x, eff_label_x, dot_start_x, eff_dots_x1, page_draw_x, n_dots, dots_str = chosen_geom

    baseline_y = eff_y + chosen_fs * 0.90
    word_placements: list[tuple[float, float, str]] = []
    min_x = eff_label_x
    max_x = eff_label_x

    if prefix_out:
        word_placements.append((eff_prefix_x, baseline_y, prefix_out))
        min_x = min(min_x, eff_prefix_x)
        max_x = max(max_x, eff_prefix_x + float(font.text_length(prefix_out, fontsize=chosen_fs)))

    if label_vi:
        word_placements.append((eff_label_x, baseline_y, label_vi))
        min_x = min(min_x, eff_label_x)
        max_x = max(max_x, eff_label_x + float(font.text_length(label_vi, fontsize=chosen_fs)))

    if n_dots > 0 and dots_str:
        w_dots = float(font.text_length(dots_str, fontsize=chosen_fs))
        dots_draw_x = max(dot_start_x, eff_dots_x1 - w_dots)
        word_placements.append((dots_draw_x, baseline_y, dots_str))
        min_x = min(min_x, dots_draw_x)
        max_x = max(max_x, dots_draw_x + w_dots)

    if page_out:
        w_page_final = float(font.text_length(page_out, fontsize=chosen_fs))
        word_placements.append((page_draw_x, baseline_y, page_out))
        min_x = min(min_x, page_draw_x)
        max_x = max(max_x, page_draw_x + w_page_final)

    row_h = max(4.0, chosen_fs * 1.15)
    rendered_bbox = BBoxPt(
        x=min_x,
        y=eff_y,
        width=max(4.0, max_x - min_x),
        height=row_h,
    )

    if block.needs_stroke_halo and word_placements:
        _draw_stroke_halo_backdrop(
            page=page,
            word_placements=word_placements,
            font=font,
            fontsize=chosen_fs,
            stroke_hex=block.stroke_color_hex,
            morph=None,
            approx_rect=fitz.Rect(rendered_bbox.to_rect_tuple()),
        )

    if word_placements:
        tw = fitz.TextWriter(page.rect)
        for wx, wy, wtxt in word_placements:
            tw.append((wx, wy), wtxt, font=font, fontsize=chosen_fs)
        fg_color = _parse_hex_color(block.color_hex, (0.1, 0.1, 0.1))
        tw.write_text(page, color=fg_color)

    effective_scale = round(chosen_scale * user_font_scale, 4)
    return {
        "block_id": block.block_id,
        "str_id": block.str_id,
        "font_key": font_key,
        "auto_scale": chosen_scale,
        "effective_scale": effective_scale,
        "font_size_pt": round(chosen_fs, 2),
        "line_count": 1,
        "overflow": (not fitted),
        "rendered_bbox": rendered_bbox,
        "rendered_line_rects": [rendered_bbox],
        "source_bbox": block.bbox_pt,
        "target_text": target_text,
    }


def _render_single_block(
    page: fitz.Page,
    block: TextBlockRecord,
    target_text: str,
    override: dict[str, Any],
    registry: FontRegistry,
    ws_dir: Path,
    global_icons: dict[str, InlineIconRef],
    page_blocks: list[TextBlockRecord] | None = None,
    protected_zones: list[BBoxPt] | None = None,
    body_cols: list[tuple[float, float]] | None = None,
    graphic_obstacles: list[BBoxPt] | None = None,
    border_segments: list[BBoxPt] | None = None,
    cleaned_page: fitz.Page | None = None,
) -> dict[str, Any]:
    dx_pt = float(override.get("dx_pt", 0.0))
    dy_pt = float(override.get("dy_pt", 0.0))
    width_delta_pt = float(override.get("width_delta_pt", 0.0))
    explicit_width_pt = override.get("width_pt")
    user_font_scale = max(0.4, min(2.5, float(override.get("font_scale", 1.0))))
    explicit_align = override.get("alignment")

    font_key = registry.select_key(block, target_text)
    font = registry.get_font(font_key)
    registry.register_on_page(page, font_key)

    # Dedicated structured 1-line renderer for Table of Contents rows
    if block.toc_structure is not None:
        return _render_toc_row(
            page=page,
            block=block,
            target_text=target_text,
            override=override,
            registry=registry,
            font_key=font_key,
            font=font,
        )

    icon_lookup = dict(global_icons)
    for ic in block.inline_icons:
        icon_lookup[ic.token] = ic

    align = str(explicit_align or block.alignment or "left").strip().lower()

    has_manual_geom = (explicit_width_pt is not None) or (abs(width_delta_pt) > 0.01) or (abs(dx_pt) > 0.01)
    if not has_manual_geom and page_blocks is not None and not block.flow_bands:
        auto_x, auto_w, auto_align = _compute_safe_single_line_bounds(
            block=block,
            target_text=target_text,
            align=align,
            font=font,
            icon_lookup=icon_lookup,
            page_w=float(page.rect.width),
            page_blocks=page_blocks,
            protected_zones=protected_zones or [],
            body_cols=body_cols or [],
            graphic_obstacles=graphic_obstacles or [],
            border_segments=border_segments or [],
        )
        eff_x = auto_x
        eff_w = max(8.0, auto_w)
        if not explicit_align:
            align = auto_align
    else:
        eff_x = block.bbox_pt.x + dx_pt
        base_w = float(explicit_width_pt) if explicit_width_pt is not None else (block.bbox_pt.width + width_delta_pt)
        eff_w = max(8.0, base_w)

    eff_y = block.bbox_pt.y + dy_pt
    eff_h = max(6.0, block.bbox_pt.height)

    rot_deg = float(block.rotation_deg)
    is_rotated = abs(rot_deg) > 1.0
    is_vertical_banner = is_rotated and (45.0 <= (abs(rot_deg) % 180.0) <= 135.0) and (eff_h > eff_w * 1.4)

    # Vertical Diacritic Clearance for large uppercase Vietnamese headings adjacent to a line immediately above
    diacritic_clearance_applied = False
    if (
        not is_rotated
        and block.font_size_pt >= 20.0
        and page_blocks is not None
        and has_vietnamese_diacritic(target_text)
        and abs(dy_pt) < 0.01
    ):
        upper_y1: float | None = None
        for other in page_blocks:
            if other.block_id == block.block_id:
                continue
            ob = other.bbox_pt
            if ob.y >= block.bbox_pt.y:
                continue
            if ob.x1 <= eff_x or ob.x >= eff_x + eff_w:
                continue
            if ob.y1 > eff_y - 2.0 and ob.y1 < eff_y + eff_h * 0.45:
                upper_y1 = ob.y1 if upper_y1 is None else max(upper_y1, ob.y1)
        if upper_y1 is not None:
            needed_shift = max(0.0, (upper_y1 + 2.5) - eff_y)
            shift = min(needed_shift, eff_h * 0.16)
            if shift > 0.1:
                eff_y += shift
                eff_h = max(6.0, eff_h - shift)
                diacritic_clearance_applied = True

    flow_w = eff_h if is_vertical_banner else eff_w
    flow_h = eff_w if is_vertical_banner else eff_h
    max_line_w = flow_w * WRAP_WIDTH_SLACK
    if not is_rotated and border_segments:
        for seg in border_segments:
            if seg.width <= 4.0 and seg.height >= 12.0:
                if seg.y1 > eff_y + 1.5 and seg.y < eff_y + eff_h - 1.5:
                    if (eff_x + flow_w * 0.75) <= seg.x <= (eff_x + max_line_w + 3.0):
                        max_line_w = min(max_line_w, max(8.0, seg.x - eff_x - 3.5))
    max_box_h = flow_h * HEIGHT_FIT_SLACK

    # Prepare non-rectangular flow_bands & per-block graphic obstacles (non-rotated blocks only)
    shifted_flow_bands: list[BBoxPt] = []
    if not is_rotated and block.flow_bands and (explicit_width_pt is None and abs(width_delta_pt) < 0.01):
        shifted_flow_bands = [
            BBoxPt(x=b.x + dx_pt, y=b.y + dy_pt, width=b.width, height=b.height)
            for b in block.flow_bands
        ]
    line_obstacles = (
        _filter_block_line_obstacles(block, graphic_obstacles or [])
        if (not is_rotated and graphic_obstacles)
        else []
    )
    use_banded_bounds = (not is_rotated) and (bool(shifted_flow_bands) or bool(line_obstacles))

    if is_rotated and not is_vertical_banner:
        fit_scales: tuple[float, ...] = (1.00, 0.96, 0.92, 0.88, 0.84, 0.78, 0.72, 0.66)
    elif diacritic_clearance_applied:
        fit_scales = (0.90, 0.88, 0.84)
    elif shifted_flow_bands:
        fit_scales = BANDED_FIT_SCALES
    else:
        fit_scales = AUTO_FIT_SCALES

    # Re-synthesize dot-leader counts dynamically for Index / TOC rows when toc_structure is None
    dot_match = None if "\n" in target_text else DOT_LEADER_SPLIT_RE.match(target_text.strip())
    effective_target_text = target_text

    base_fs = block.optical_font_size_pt if block.optical_font_size_pt > 0.0 else block.font_size_pt

    # Detect a tall leading inline icon (drop-cap badge / phase emblem) so continuation lines wrap right of it
    lead_icon_ref: InlineIconRef | None = None
    if not is_rotated and align in ("left", "justify"):
        m_lead_icon = ICON_TOKEN_RE.match(effective_target_text.lstrip())
        if m_lead_icon is not None:
            lead_icon_ref = icon_lookup.get(m_lead_icon.group(0))

    chosen_scale = fit_scales[-1]
    chosen_lines: list[WrappedLine] = []
    chosen_fs = max(4.5, base_fs * user_font_scale * chosen_scale)
    chosen_lh = _resolve_line_height(block, chosen_fs, base_fs)
    chosen_h = 0.0
    overflow = True

    for scale in fit_scales:
        fs = max(4.5, base_fs * user_font_scale * scale)
        cur_lh = _resolve_line_height(block, fs, base_fs)
        # Decouple inline icon scale from prose font scaling so icons stay crisp at native 1.0x size
        icon_scale = 1.0 if scale >= 0.84 else max(0.88, scale / 0.84)
        candidate_text = effective_target_text
        if dot_match is not None:
            left_part, right_part = dot_match.group(1).strip(), dot_match.group(2).strip()
            w_left = float(font.text_length(left_part, fontsize=fs))
            w_right = float(font.text_length(" " + right_part, fontsize=fs))
            dot_unit = " ."
            w_dot = max(1.0, float(font.text_length(dot_unit, fontsize=fs)))
            avail_dots = (flow_w * 0.98) - w_left - w_right
            if avail_dots >= w_dot * 2:
                n_dots = max(2, int(avail_dots // w_dot))
                candidate_text = f"{left_part}{dot_unit * n_dots} {right_part}"

        tall_lead_iw = 0.0
        tall_lead_ih = 0.0
        tall_lead_indent_dx = 0.0
        if lead_icon_ref is not None:
            cand_iw = max(4.0, lead_icon_ref.width_pt * icon_scale)
            cand_ih = max(4.0, lead_icon_ref.height_pt * icon_scale)
            if cand_ih > cur_lh * 1.15 and cand_iw < flow_w * 0.45:
                cur_space_w = float(font.text_length(" ", fontsize=fs))
                icon_pad = max(4.8, cand_iw * 0.24) if cand_iw >= 18.0 else 2.0
                tall_lead_iw = cand_iw
                tall_lead_ih = cand_ih
                tall_lead_indent_dx = cand_iw + icon_pad + cur_space_w

        bounds_fn: Callable[[int, float], tuple[float, float]] | None = None
        if use_banded_bounds or tall_lead_ih > 0.0:
            border_right_cap = eff_x + (max_line_w / WRAP_WIDTH_SLACK)
            lead_orig_x0 = (
                lead_icon_ref.orig_bbox_pt.x + dx_pt
                if (lead_icon_ref is not None and lead_icon_ref.orig_bbox_pt is not None)
                else eff_x
            )

            def _make_bounds_fn(
                cur_eff_y: float,
                cur_eff_x: float,
                cur_eff_w: float,
                bound_lh: float,
                lead_ih: float,
                lead_dx: float,
                lead_x0: float,
                r_cap: float,
                banded: bool,
            ) -> Callable[[int, float], tuple[float, float]]:
                def _fn(line_idx: int, cur_fs: float) -> tuple[float, float]:
                    if banded:
                        y_top = cur_eff_y + line_idx * bound_lh
                        lx0, lx1 = _resolve_line_x_interval(
                            y_top=y_top,
                            line_h=bound_lh,
                            eff_x=cur_eff_x,
                            eff_w=cur_eff_w,
                            flow_bands=shifted_flow_bands,
                            line_obstacles=line_obstacles,
                        )
                    else:
                        lx0 = cur_eff_x
                        lx1 = min(cur_eff_x + cur_eff_w, r_cap)
                    if lead_ih > 0.0:
                        if line_idx == 0 and lead_x0 < lx0 - 4.0:
                            # Anchor tall leading icon at its real left edge instead of double-indenting into flow_bands[0]
                            lx0 = max(cur_eff_x, lead_x0)
                        elif line_idx >= 1 and (line_idx * bound_lh) < (lead_ih - 0.5):
                            base_icon_x0 = min(cur_eff_x, lead_x0) if lead_x0 >= cur_eff_x - 2.0 else cur_eff_x
                            indented_x0 = max(lx0, base_icon_x0 + lead_dx)
                            if lx1 - indented_x0 >= max(32.0, cur_fs * 3.0):
                                lx0 = indented_x0
                    return lx0, lx1
                return _fn

            bounds_fn = _make_bounds_fn(
                eff_y,
                eff_x,
                eff_w,
                cur_lh,
                tall_lead_ih,
                tall_lead_indent_dx,
                lead_orig_x0,
                border_right_cap,
                use_banded_bounds,
            )

        lines, horiz_over = _wrap_text_and_icons(
            target_text=candidate_text,
            font=font,
            fontsize=fs,
            max_line_width=max_line_w,
            icon_scale=icon_scale,
            icon_lookup=icon_lookup,
            line_bounds_fn=bounds_fn,
            default_x_left=eff_x,
            default_slot_width=flow_w,
        )
        total_h = _compute_wrapped_height(lines, fs, line_height=cur_lh)
        chosen_scale = scale
        chosen_lines = lines
        chosen_fs = fs
        chosen_lh = cur_lh
        chosen_h = total_h
        if total_h <= max_box_h and not horiz_over:
            overflow = False
            break

    line_height = chosen_lh
    space_w = float(font.text_length(" ", fontsize=chosen_fs))

    # Determine local staging coordinates (handles rotated sidebar banners near page edges cleanly)
    cx = eff_x + eff_w * 0.5
    cy = eff_y + eff_h * 0.5

    morph: tuple[fitz.Point, fitz.Matrix] | None = None
    if is_rotated:
        # Stage around horizontal center of page if block sits close to left/right margin
        needs_x_staging = (cx - flow_w * 0.55 < 4.0) or (cx + flow_w * 0.55 > page.rect.width - 4.0)
        stage_cx = (page.rect.width * 0.5) if needs_x_staging else cx
        stage_cy = cy
        local_left = stage_cx - flow_w * 0.5
        local_top = stage_cy - min(flow_h, chosen_h) * 0.5
        rot_mat = fitz.Matrix(rot_deg)
        if abs(cx - stage_cx) > 0.01:
            rot_mat = rot_mat * fitz.Matrix(1, 0, 0, 1, cx - stage_cx, 0.0)
        morph = (fitz.Point(stage_cx, stage_cy), rot_mat)
    else:
        local_left = eff_x
        is_banner_heading_candidate = (
            block.category.upper() == "HEADING"
            or block.is_bold
            or block.font_size_pt >= 11.0
        )
        banner_span = (
            _compute_banner_vertical_center(
                cleaned_page=cleaned_page,
                bbox=BBoxPt(x=eff_x, y=eff_y, width=eff_w, height=eff_h),
                color_hex=block.color_hex,
                font_size_pt=chosen_fs,
            )
            if (
                is_banner_heading_candidate
                and len(chosen_lines) == 1
                and abs(dy_pt) < 0.01
                and not diacritic_clearance_applied
            )
            else None
        )
        # Reject ribbon centering if another block shares the same vertical ribbon & horizontal band
        if banner_span is not None and page_blocks is not None:
            ribbon_y0_chk, ribbon_y1_chk, _ = banner_span
            for other_b in page_blocks:
                if other_b.block_id == block.block_id:
                    continue
                ob = other_b.bbox_pt
                if ob.y1 > ribbon_y0_chk + 0.5 and ob.y < ribbon_y1_chk - 0.5:
                    if ob.x1 > eff_x - 4.0 and ob.x < eff_x + eff_w + 4.0:
                        banner_span = None
                        break
        if banner_span is not None:
            ribbon_y0, ribbon_y1, ribbon_cy = banner_span
            # Give slight downward headroom for stacked uppercase Vietnamese diacritics (Ổ, Á, Ắ, Ể...)
            dia_bias = chosen_fs * 0.05 if has_vietnamese_diacritic(target_text) else 0.0
            centered_top = ribbon_cy - chosen_h * 0.5 + dia_bias
            min_top = ribbon_y0 + max(1.0, chosen_fs * 0.10)
            max_top = max(min_top, ribbon_y1 - chosen_h - 0.8)
            local_top = max(min_top, min(max_top, centered_top))
        elif len(chosen_lines) == 1 and align == "center" and eff_h > chosen_fs * 1.4 and not diacritic_clearance_applied:
            local_top = eff_y + max(0.0, (eff_h - chosen_h) * 0.5)
        else:
            local_top = eff_y

    baseline_ratio = 0.95 if diacritic_clearance_applied else 0.90
    baseline_0 = local_top + chosen_fs * baseline_ratio
    word_placements: list[tuple[float, float, str]] = []
    icon_placements: list[tuple[fitz.Rect, Path]] = []
    rendered_line_rects: list[BBoxPt] = []

    rendered_min_x = local_left + flow_w
    rendered_max_x = local_left

    for line_idx, wline in enumerate(chosen_lines):
        if not wline.atoms:
            continue
        baseline_y = baseline_0 + line_idx * line_height
        line_left = local_left if is_rotated else wline.x_left
        line_slot_w = flow_w if is_rotated else (wline.slot_width if wline.slot_width > 0.0 else flow_w)

        extra_space = 0.0
        if align == "center":
            cursor_x = line_left + (line_slot_w - wline.width_pt) * 0.5
        elif align == "right":
            cursor_x = line_left + (line_slot_w - wline.width_pt)
        elif align == "justify" and not wline.is_paragraph_end and wline.width_pt < line_slot_w:
            space_slots = sum(1 for idx, a in enumerate(wline.atoms) if idx > 0 and a.space_before)
            if space_slots >= 2:
                candidate_extra = (line_slot_w - wline.width_pt) / space_slots
                if candidate_extra <= space_w * 1.25:
                    extra_space = candidate_extra
            cursor_x = line_left
        else:
            cursor_x = line_left

        line_start_x = cursor_x
        rendered_min_x = min(rendered_min_x, cursor_x)

        # Group contiguous words between icons so TextWriter emits clean multi-word runs
        run_text_parts: list[str] = []
        run_start_x = cursor_x
        word_line_min_x: float | None = None
        word_line_max_x: float | None = None

        for atom_idx, atom in enumerate(wline.atoms):
            prev_atom = wline.atoms[atom_idx - 1] if atom_idx > 0 else None
            gap = _gap_before_atom(prev_atom, atom, space_w)
            if atom_idx > 0 and atom.space_before:
                gap += extra_space

            if atom.kind == "word":
                if not run_text_parts:
                    cursor_x += gap
                    run_start_x = cursor_x
                    run_text_parts.append(atom.value)
                    cursor_x += atom.width_pt
                elif extra_space == 0.0 and prev_atom is not None and prev_atom.kind == "word":
                    sep = " " if atom.space_before else ""
                    run_text_parts.append(sep + atom.value)
                    cursor_x += gap + atom.width_pt
                else:
                    word_placements.append((run_start_x, baseline_y, "".join(run_text_parts)))
                    run_text_parts = [atom.value]
                    cursor_x += gap
                    run_start_x = cursor_x
                    cursor_x += atom.width_pt
                word_line_min_x = run_start_x if word_line_min_x is None else min(word_line_min_x, run_start_x)
                word_line_max_x = cursor_x if word_line_max_x is None else max(word_line_max_x, cursor_x)
            else:
                if run_text_parts:
                    word_placements.append((run_start_x, baseline_y, "".join(run_text_parts)))
                    run_text_parts = []

                cursor_x += gap
                if not is_rotated and line_idx == 0 and atom_idx == 0 and atom.height_pt > line_height * 1.15:
                    iy0 = local_top
                else:
                    mid_y = baseline_y - chosen_fs * 0.36
                    iy0 = mid_y - atom.height_pt * 0.5
                icon_rect = fitz.Rect(cursor_x, iy0, cursor_x + atom.width_pt, iy0 + atom.height_pt)
                if atom.icon_ref is not None:
                    asset_path = _resolve_icon_asset_path(ws_dir, atom.icon_ref)
                    if asset_path is not None:
                        icon_placements.append((icon_rect, asset_path))
                cursor_x += atom.width_pt

        if run_text_parts:
            word_placements.append((run_start_x, baseline_y, "".join(run_text_parts)))

        rendered_max_x = max(rendered_max_x, cursor_x)
        if not is_rotated:
            max_icon_h = max((a.height_pt for a in wline.atoms if a.kind == "icon"), default=0.0)
            lr_y = local_top + line_idx * line_height
            if max_icon_h > chosen_fs * 1.35 and word_line_min_x is not None and word_line_max_x is not None:
                # Keep prose line bbox tight to actual glyph height so tall leading callout badges ([A]..[H])
                # don't inflate the prose line rect downward onto wrapped continuation lines!
                rendered_line_rects.append(
                    BBoxPt(
                        x=word_line_min_x,
                        y=lr_y,
                        width=max(2.0, word_line_max_x - word_line_min_x),
                        height=chosen_fs * 1.15,
                    )
                )
            else:
                lr_h = max(chosen_fs * 1.15, max_icon_h)
                rendered_line_rects.append(
                    BBoxPt(
                        x=line_start_x,
                        y=lr_y,
                        width=max(2.0, cursor_x - line_start_x),
                        height=lr_h,
                    )
                )

    if rendered_max_x <= rendered_min_x:
        rendered_min_x = eff_x
        rendered_max_x = eff_x + eff_w

    if is_rotated:
        rad = math.radians(rot_deg)
        cos_a = abs(math.cos(rad))
        sin_a = abs(math.sin(rad))
        span_w = max(8.0, rendered_max_x - rendered_min_x)
        span_h = max(6.0, chosen_h)
        rot_w = span_w * cos_a + span_h * sin_a
        rot_h = span_w * sin_a + span_h * cos_a
        rendered_bbox = BBoxPt(
            x=cx - rot_w * 0.5,
            y=cy - rot_h * 0.5,
            width=rot_w,
            height=rot_h,
        )
        rendered_line_rects = [rendered_bbox]
    else:
        rendered_bbox = BBoxPt(
            x=rendered_min_x,
            y=local_top,
            width=max(4.0, rendered_max_x - rendered_min_x),
            height=max(4.0, chosen_h),
        )
        if not rendered_line_rects:
            rendered_line_rects = [rendered_bbox]

    if block.needs_stroke_halo and word_placements:
        _draw_stroke_halo_backdrop(
            page=page,
            word_placements=word_placements,
            font=font,
            fontsize=chosen_fs,
            stroke_hex=block.stroke_color_hex,
            morph=morph,
            approx_rect=fitz.Rect(rendered_bbox.to_rect_tuple()),
        )

    if word_placements:
        tw = fitz.TextWriter(page.rect)
        for wx, wy, wtxt in word_placements:
            tw.append((wx, wy), wtxt, font=font, fontsize=chosen_fs)
        fg_color = _parse_hex_color(block.color_hex, (0.1, 0.1, 0.1))
        if morph is not None:
            tw.write_text(page, color=fg_color, morph=morph)
        else:
            tw.write_text(page, color=fg_color)

    for icon_rect, asset_path in icon_placements:
        if is_rotated and morph is not None:
            # Map icon center through same rotation around block center
            icx = (icon_rect.x0 + icon_rect.x1) * 0.5 - morph[0].x
            icy = (icon_rect.y0 + icon_rect.y1) * 0.5 - morph[0].y
            rad = math.radians(-rot_deg)
            rcx = cx + (icx * math.cos(rad) - icy * math.sin(rad))
            rcy = cy + (icx * math.sin(rad) + icy * math.cos(rad))
            iw, ih = icon_rect.width, icon_rect.height
            placed_rect = fitz.Rect(rcx - iw * 0.5, rcy - ih * 0.5, rcx + iw * 0.5, rcy + ih * 0.5)
            page.insert_image(placed_rect, filename=str(asset_path), overlay=True)
        else:
            page.insert_image(icon_rect, filename=str(asset_path), overlay=True)

    effective_scale = round(chosen_scale * user_font_scale, 4)
    return {
        "block_id": block.block_id,
        "str_id": block.str_id,
        "font_key": font_key,
        "auto_scale": chosen_scale,
        "effective_scale": effective_scale,
        "font_size_pt": round(chosen_fs, 2),
        "line_count": len(chosen_lines),
        "overflow": overflow,
        "rendered_bbox": rendered_bbox,
        "rendered_line_rects": rendered_line_rects,
        "source_bbox": block.bbox_pt,
        "orig_line_rects": list(block.orig_line_rects),
        "target_text": target_text,
    }


def _detect_block_collisions(block_reports: list[dict[str, Any]]) -> list[tuple[str, str]]:
    collisions: list[tuple[str, str]] = []
    n = len(block_reports)
    for i in range(n):
        rb_i: BBoxPt = block_reports[i]["rendered_bbox"]
        sb_i: BBoxPt = block_reports[i]["source_bbox"]
        orig_i: list[BBoxPt] = block_reports[i].get("orig_line_rects") or [sb_i]
        lines_i: list[BBoxPt] = block_reports[i].get("rendered_line_rects") or [rb_i]
        fs_i = float(block_reports[i].get("font_size_pt", 10.0))
        vi_i = has_vietnamese_diacritic(str(block_reports[i].get("target_text", "")))
        for j in range(i + 1, n):
            rb_j: BBoxPt = block_reports[j]["rendered_bbox"]
            sb_j: BBoxPt = block_reports[j]["source_bbox"]
            orig_j: list[BBoxPt] = block_reports[j].get("orig_line_rects") or [sb_j]
            lines_j: list[BBoxPt] = block_reports[j].get("rendered_line_rects") or [rb_j]
            fs_j = float(block_reports[j].get("font_size_pt", 10.0))
            vi_j = has_vietnamese_diacritic(str(block_reports[j].get("target_text", "")))

            is_large_vi_above = (fs_i >= 20.0 and vi_i and sb_j.y < sb_i.y) or (
                fs_j >= 20.0 and vi_j and sb_i.y < sb_j.y
            )
            pad_tol = -0.5 if is_large_vi_above else -1.5

            hit = False
            for idx_li, li in enumerate(lines_i):
                ri = (
                    BBoxPt(li.x, li.y - 1.5, li.width, li.height + 1.5)
                    if (idx_li == 0 and fs_i >= 18.0 and vi_i)
                    else li
                )
                for idx_lj, lj in enumerate(lines_j):
                    rj = (
                        BBoxPt(lj.x, lj.y - 1.5, lj.width, lj.height + 1.5)
                        if (idx_lj == 0 and fs_j >= 18.0 and vi_j)
                        else lj
                    )
                    if ri.intersects(rj, padding=pad_tol):
                        hit = True
                        break
                if hit:
                    break

            if hit:
                originally_overlapping = any(
                    oi.intersects(oj, padding=-1.0) for oi in orig_i for oj in orig_j
                )
                stayed_inside = sb_i.contains(rb_i, tolerance=2.5) and sb_j.contains(rb_j, tolerance=2.5)
                if not (originally_overlapping and stayed_inside and not is_large_vi_above):
                    collisions.append((block_reports[i]["block_id"], block_reports[j]["block_id"]))
    return collisions


def _save_flagged_comparison_webp(
    ref_page: fitz.Page,
    loc_page: fitz.Page,
    out_webp: Path,
    flagged_rects: list[BBoxPt],
) -> None:
    save_flagged_comparison_webp(ref_page, loc_page, out_webp, flagged_rects)


def _compute_vertical_stack_dy(
    blk: TextBlockRecord,
    prev_rep: dict[str, Any] | None,
    prev_blk: TextBlockRecord | None,
    active_page_blks: list[TextBlockRecord],
    pinfo: PageInfo,
) -> float:
    """Preserve natural inter-paragraph gap for stacked same-column prose blocks without side anchors."""
    if prev_rep is None or prev_blk is None:
        return 0.0
    if abs(blk.rotation_deg) > 1.0 or abs(prev_blk.rotation_deg) > 1.0:
        return 0.0
    if blk.category.upper() != "BODY" or prev_blk.category.upper() != "BODY":
        return 0.0
    if blk.flow_bands or prev_blk.flow_bands or blk.toc_structure or prev_blk.toc_structure:
        return 0.0
    if blk.bbox_pt.width < 80.0 or prev_blk.bbox_pt.width < 80.0:
        return 0.0
    if abs(blk.bbox_pt.x - prev_blk.bbox_pt.x) > 8.0 or abs(blk.bbox_pt.x1 - prev_blk.bbox_pt.x1) > 18.0:
        return 0.0

    orig_gap = blk.bbox_pt.y - prev_blk.bbox_pt.y1
    if not (1.5 <= orig_gap <= 18.0):
        return 0.0

    # Stay anchored if a CLOSE horizontal neighbor (margin callout / table cell), nearby illustration,
    # mockup, or horizontal border sits beside/between prev_blk and blk — without letting an unrelated
    # 2nd column disable stack rhythm!
    band_y0 = prev_blk.bbox_pt.y1 - 1.0
    band_y1 = blk.bbox_pt.y1 + 2.0
    for other in active_page_blks:
        if other.block_id in (blk.block_id, prev_blk.block_id):
            continue
        ob = other.bbox_pt
        if ob.y1 > blk.bbox_pt.y - 2.0 and ob.y < blk.bbox_pt.y1 + 2.0:
            if ob.x1 <= blk.bbox_pt.x + 2.0:
                h_gap = max(0.0, blk.bbox_pt.x - ob.x1)
                if h_gap <= 12.0 or (h_gap <= 24.0 and ob.width < 100.0):
                    return 0.0
            elif ob.x >= blk.bbox_pt.x1 - 2.0:
                h_gap = max(0.0, ob.x - blk.bbox_pt.x1)
                if h_gap <= 12.0 or (h_gap <= 24.0 and ob.width < 100.0):
                    return 0.0
    for obs in list(pinfo.graphic_obstacles) + list(pinfo.protected_mockup_zones):
        if obs.y1 > band_y0 and obs.y < band_y1:
            if obs.x1 >= blk.bbox_pt.x - 24.0 and obs.x <= blk.bbox_pt.x1 + 24.0:
                return 0.0
    for seg in pinfo.border_segments:
        if seg.height <= 4.0 and seg.width >= 20.0:
            if prev_blk.bbox_pt.y1 - 2.0 <= seg.y <= blk.bbox_pt.y + 2.0:
                if seg.x1 > blk.bbox_pt.x and seg.x < blk.bbox_pt.x1:
                    return 0.0

    prev_rb: BBoxPt = prev_rep["rendered_bbox"]
    prev_fs = float(prev_rep.get("font_size_pt", prev_blk.font_size_pt))
    prev_lh = _resolve_line_height(
        prev_blk,
        prev_fs,
        prev_blk.optical_font_size_pt if prev_blk.optical_font_size_pt > 0.0 else prev_blk.font_size_pt,
    )
    prev_rendered_y1 = prev_rb.y1

    # Case A: Previous paragraph became noticeably shorter -> close excessive empty whitespace gap cleanly
    if prev_rendered_y1 < prev_blk.bbox_pt.y1 - prev_lh * 0.75:
        desired_y = prev_rendered_y1 + orig_gap
        delta = desired_y - blk.bbox_pt.y
        return round(max(-prev_lh * 1.5, min(0.0, delta)), 2)

    # Case B: Previous paragraph grew slightly taller -> nudge down gently ONLY within available lower clearance
    min_safe_y = prev_rendered_y1 + max(2.0, min(orig_gap, 5.0))
    if min_safe_y > blk.bbox_pt.y + 0.5:
        next_floor_y = pinfo.height_pt - 6.0
        for other in active_page_blks:
            if other.block_id in (blk.block_id, prev_blk.block_id):
                continue
            ob = other.bbox_pt
            if ob.x1 > blk.bbox_pt.x + 2.0 and ob.x < blk.bbox_pt.x1 - 2.0 and ob.y >= blk.bbox_pt.y1 - 1.0:
                next_floor_y = min(next_floor_y, ob.y - 2.0)
        for obs in list(pinfo.graphic_obstacles) + list(pinfo.protected_mockup_zones):
            if obs.x1 > blk.bbox_pt.x + 2.0 and obs.x < blk.bbox_pt.x1 - 2.0 and obs.y >= blk.bbox_pt.y1 - 1.0:
                next_floor_y = min(next_floor_y, obs.y - 2.0)
        for seg in pinfo.border_segments:
            if seg.height <= 4.0 and seg.width >= 16.0:
                if seg.x1 > blk.bbox_pt.x + 2.0 and seg.x < blk.bbox_pt.x1 - 2.0 and seg.y >= blk.bbox_pt.y1 - 1.0:
                    next_floor_y = min(next_floor_y, seg.y - 2.0)
        max_down = max(0.0, next_floor_y - blk.bbox_pt.y1)
        return round(min(6.0, min_safe_y - blk.bbox_pt.y, max_down), 2)

    return 0.0


def render_localized_pages(
    cleaned_pdf: Path,
    ws_dir: Path,
    fonts_dir: Path,
    page_numbers: list[int] | None = None,
) -> dict[str, Any]:
    """Typeset Vietnamese translations & dynamic inline icons onto cleaned_pdf with geometric & visual QA."""
    cleaned_pdf = Path(cleaned_pdf)
    ws_dir = Path(ws_dir)
    fonts_dir = Path(fonts_dir)
    (ws_dir / "comparisons").mkdir(parents=True, exist_ok=True)

    registry = FontRegistry(fonts_dir)

    analysis_path = ws_dir / "01_Page_Analysis.json"
    pages_info: dict[int, PageInfo] = {}
    if analysis_path.exists():
        raw_pa = json.loads(analysis_path.read_text(encoding="utf-8"))
        for item in raw_pa.get("pages", []):
            pi = PageInfo.from_dict(item)
            pages_info[pi.page_number] = pi

    boxes_path = ws_dir / "layout_boxes.json"
    all_blocks: list[TextBlockRecord] = []
    if boxes_path.exists():
        raw_boxes = json.loads(boxes_path.read_text(encoding="utf-8"))
        all_blocks = [TextBlockRecord.from_dict(b) for b in raw_boxes.get("blocks", [])]

    blocks_by_page: dict[int, list[TextBlockRecord]] = {}
    global_icons: dict[str, InlineIconRef] = {}
    for blk in all_blocks:
        blocks_by_page.setdefault(blk.page_number, []).append(blk)
        for ic in blk.inline_icons:
            global_icons.setdefault(ic.token, ic)

    trans_path = ws_dir / "translations_map.json"
    translations_map: dict[str, str] = (
        json.loads(trans_path.read_text(encoding="utf-8")) if trans_path.exists() else {}
    )

    overrides_path = ws_dir / "layout_overrides.json"
    overrides_map: dict[str, dict[str, Any]] = (
        json.loads(overrides_path.read_text(encoding="utf-8")) if overrides_path.exists() else {}
    )

    state_path = ws_dir / "progress.json"
    state: JobState | None = None
    if state_path.exists():
        state = JobState.from_dict(json.loads(state_path.read_text(encoding="utf-8")))

    draft_path = ws_dir / "localized_draft.pdf"
    cleaned_doc = fitz.open(cleaned_pdf)
    requested_set = set(page_numbers) if page_numbers is not None else None
    preserve_unrequested = False
    if requested_set is not None and draft_path.exists():
        try:
            draft_bytes = draft_path.read_bytes()
            candidate_doc = fitz.open(stream=draft_bytes, filetype="pdf")
            if len(candidate_doc) == len(cleaned_doc):
                doc = candidate_doc
                preserve_unrequested = True
            else:
                candidate_doc.close()
                doc = fitz.open(cleaned_pdf)
        except Exception:
            doc = fitz.open(cleaned_pdf)
    else:
        doc = fitz.open(cleaned_pdf)

    ref_doc: fitz.Document | None = None
    try:
        if state and state.input_pdf and Path(state.input_pdf).exists():
            ref_doc = fitz.open(state.input_pdf)
            if ref_doc.is_encrypted or ref_doc.needs_pass:
                ref_doc.authenticate("")
        else:
            ref_doc = fitz.open(cleaned_pdf)

        index_path = ws_dir / "cleaned_pages_index.json"
        if index_path.exists():
            idx_data = json.loads(index_path.read_text(encoding="utf-8"))
            doc_page_numbers = [int(p) for p in idx_data.get("page_numbers", [])]
            if len(doc_page_numbers) != len(doc):
                doc_page_numbers = list(range(1, len(doc) + 1))
        else:
            doc_page_numbers = list(range(1, len(doc) + 1))

        rendered_pages: list[int] = []
        auto_pass_pages: list[int] = []
        flagged_pages: list[int] = []
        page_reports: list[dict[str, Any]] = []
        total_blocks_rendered = 0
        total_error_count = 0
        total_warning_count = 0
        total_issue_counts: Counter[str] = Counter()

        for doc_idx, pno in enumerate(doc_page_numbers):
            if requested_set is not None and pno not in requested_set:
                continue

            if preserve_unrequested:
                # Replace only this page with a fresh cleaned page so all other already-typeset pages stay intact!
                doc.delete_page(doc_idx)
                doc.insert_pdf(cleaned_doc, from_page=doc_idx, to_page=doc_idx, start_at=doc_idx)

            page = doc[doc_idx]
            cleaned_page = cleaned_doc[min(doc_idx, len(cleaned_doc) - 1)]
            ref_idx = (pno - 1) if (ref_doc is not None and len(ref_doc) >= pno and len(ref_doc) != len(doc)) else doc_idx
            ref_page = ref_doc[min(ref_idx, len(ref_doc) - 1)] if ref_doc is not None else page

            pinfo = pages_info.get(
                pno,
                PageInfo(
                    page_number=pno,
                    width_pt=float(page.rect.width),
                    height_pt=float(page.rect.height),
                ),
            )
            page_blk_list = blocks_by_page.get(pno, [])
            active_page_blks = [
                b for b in page_blk_list if not _is_protected(b.bbox_pt, pinfo.protected_mockup_zones)
            ]
            body_cols = _infer_page_columns(active_page_blks, float(page.rect.width))

            block_reports: list[dict[str, Any]] = []
            rendered_history: list[tuple[TextBlockRecord, dict[str, Any]]] = []
            for blk in active_page_blks:
                ov = dict(overrides_map.get(blk.block_id, {}))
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

                if not target_text.strip():
                    continue

                if "dy_pt" not in ov:
                    prev_pair: tuple[TextBlockRecord, dict[str, Any]] | None = None
                    for cand_blk, cand_rep in reversed(rendered_history):
                        h_overlap = min(blk.bbox_pt.x1, cand_blk.bbox_pt.x1) - max(blk.bbox_pt.x, cand_blk.bbox_pt.x)
                        if h_overlap > 10.0 and cand_blk.bbox_pt.y < blk.bbox_pt.y:
                            prev_pair = (cand_blk, cand_rep)
                            break
                    if prev_pair is not None:
                        stack_dy = _compute_vertical_stack_dy(
                            blk=blk,
                            prev_rep=prev_pair[1],
                            prev_blk=prev_pair[0],
                            active_page_blks=active_page_blks,
                            pinfo=pinfo,
                        )
                        if abs(stack_dy) >= 0.5:
                            ov["dy_pt"] = stack_dy

                rep = _render_single_block(
                    page=page,
                    block=blk,
                    target_text=target_text,
                    override=ov,
                    registry=registry,
                    ws_dir=ws_dir,
                    global_icons=global_icons,
                    page_blocks=active_page_blks,
                    protected_zones=pinfo.protected_mockup_zones,
                    body_cols=body_cols,
                    graphic_obstacles=pinfo.graphic_obstacles,
                    border_segments=pinfo.border_segments,
                    cleaned_page=cleaned_page,
                )
                block_reports.append(rep)
                rendered_history.append((blk, rep))
                total_blocks_rendered += 1

            qa_out = audit_page_visual_layout(
                orig_page=ref_page,
                cleaned_page=cleaned_page,
                loc_page=page,
                page_info=pinfo,
                active_blocks=active_page_blks,
                block_reports=block_reports,
            )

            collisions = _detect_block_collisions(block_reports)
            qa_collision_pairs = [
                (str(iss["block_id"]), str(iss["related_block_id"]))
                for iss in qa_out["issues"]
                if iss["code"] == "TEXT_BLOCK_COLLISION" and iss["block_id"] and iss["related_block_id"]
            ]
            seen_pairs = set(collisions)
            for pair in qa_collision_pairs:
                if pair not in seen_pairs and (pair[1], pair[0]) not in seen_pairs:
                    collisions.append(pair)
                    seen_pairs.add(pair)
            collided_ids = {bid for pair in collisions for bid in pair}

            offending_rects: list[BBoxPt] = list(qa_out["offending_rects"])
            min_scale_on_page = 1.0
            any_overflow = False
            any_low_scale = False

            serialized_blocks: list[dict[str, Any]] = []
            for rep in block_reports:
                sc = float(rep["auto_scale"])
                min_scale_on_page = min(min_scale_on_page, sc)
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

            page_warnings = int(qa_out["warning_count"])
            if any_low_scale:
                page_warnings += sum(1 for b in serialized_blocks if float(b["auto_scale"]) < 0.86)
            if any_overflow:
                page_warnings += sum(1 for b in serialized_blocks if b["overflow"])

            is_auto_pass = (
                (not any_low_scale)
                and (not any_overflow)
                and (len(collisions) == 0)
                and (not qa_out["has_errors"])
            )
            rendered_pages.append(pno)
            total_error_count += int(qa_out["error_count"])
            total_warning_count += page_warnings
            total_issue_counts.update(qa_out["issue_counts_by_code"])

            comp_webp_str = ""
            if is_auto_pass:
                status_label = "AUTO_VISUAL_PASS"
                auto_pass_pages.append(pno)
            else:
                status_label = "FLAGGED_FOR_VISION_QA"
                flagged_pages.append(pno)
                comp_path = ws_dir / "comparisons" / f"flagged_page_{pno:03d}.webp"
                _save_flagged_comparison_webp(ref_page, page, comp_path, offending_rects)
                comp_webp_str = str(comp_path)

            page_reports.append(
                {
                    "page_number": pno,
                    "status": status_label,
                    "min_scale": round(min_scale_on_page, 3),
                    "overflow_count": sum(1 for b in serialized_blocks if b["overflow"]),
                    "collision_pairs": [list(pair) for pair in collisions],
                    "error_count": int(qa_out["error_count"]),
                    "warning_count": page_warnings,
                    "issue_counts_by_code": qa_out["issue_counts_by_code"],
                    "layout_issues": qa_out["issues"],
                    "comparison_webp": comp_webp_str,
                    "blocks": serialized_blocks,
                }
            )

        draft_path = ws_dir / "localized_draft.pdf"
        doc.save(draft_path, garbage=3, deflate=True)

        qa_report_path = ws_dir / "06_Visual_QA_Report.json"
        merged_page_reports = list(page_reports)
        prev_page_fps: dict[str, str] = {}
        if preserve_unrequested and qa_report_path.exists():
            try:
                prev_qa = json.loads(qa_report_path.read_text(encoding="utf-8"))
                raw_prev_fps = prev_qa.get("page_cache_fingerprints")
                if isinstance(raw_prev_fps, dict):
                    prev_page_fps = {str(k): str(v) for k, v in raw_prev_fps.items()}
                else:
                    legacy_fp = str(prev_qa.get("qa_cache_fingerprint", ""))
                    if legacy_fp:
                        prev_page_fps = {
                            str(int(pp.get("page_number", 0))): legacy_fp
                            for pp in prev_qa.get("pages", [])
                            if int(pp.get("page_number", 0)) > 0
                        }
                rendered_set = set(rendered_pages)
                for prev_p in prev_qa.get("pages", []):
                    pp_no = int(prev_p.get("page_number", -1))
                    if pp_no > 0 and pp_no not in rendered_set:
                        merged_page_reports.append(prev_p)
                        total_error_count += int(prev_p.get("error_count", 0))
                        total_warning_count += int(prev_p.get("warning_count", 0))
                        for k_c, v_c in prev_p.get("issue_counts_by_code", {}).items():
                            total_issue_counts[str(k_c)] += int(v_c)
                merged_page_reports.sort(key=lambda r: int(r.get("page_number", 0)))
            except Exception:
                merged_page_reports = list(page_reports)
                prev_page_fps = {}

        all_auto_pass = sorted(
            int(p["page_number"]) for p in merged_page_reports if p.get("status") == "AUTO_VISUAL_PASS"
        )
        all_flagged = sorted(
            int(p["page_number"]) for p in merged_page_reports if p.get("status") != "AUTO_VISUAL_PASS"
        )

        all_report_pnos = [int(p["page_number"]) for p in merged_page_reports]
        qa_cache_fp = compute_qa_cache_fingerprint(ws_dir, all_report_pnos)
        page_cache_fps = dict(prev_page_fps) if preserve_unrequested else {}
        for pno in rendered_pages:
            page_cache_fps[str(pno)] = qa_cache_fp
        all_pages_fresh = bool(merged_page_reports) and all(
            page_cache_fps.get(str(int(p["page_number"]))) == qa_cache_fp for p in merged_page_reports
        )

        qa_report = {
            "passed": total_error_count == 0,
            "error_count": total_error_count,
            "warning_count": total_warning_count,
            "issue_counts_by_code": dict(sorted(total_issue_counts.items())),
            "localized_pdf": str(draft_path),
            "draft_pdf": str(draft_path),
            "rendered_pages": rendered_pages,
            "auto_pass_pages": all_auto_pass if preserve_unrequested else auto_pass_pages,
            "flagged_pages": all_flagged if preserve_unrequested else flagged_pages,
            "flagged_visual_pages": all_flagged if preserve_unrequested else flagged_pages,
            "total_blocks_rendered": total_blocks_rendered,
            "pages": merged_page_reports,
            "qa_cache_fingerprint": qa_cache_fp if all_pages_fresh else "",
            "page_cache_fingerprints": page_cache_fps,
        }
        qa_report_path.write_text(json.dumps(qa_report, ensure_ascii=False, indent=2), encoding="utf-8")
        qa_report["qa_report_path"] = str(qa_report_path)

        if state is None:
            state = JobState(
                job_id=ws_dir.name,
                input_pdf=str(cleaned_pdf),
                output_dir=str(ws_dir),
                total_pages=len(doc),
            )
        state.rendered_pages = sorted(set(state.rendered_pages) | set(rendered_pages))
        # Refresh flagged status for newly rendered pages while preserving other pages
        prev_flagged = set(state.flagged_visual_pages) - set(rendered_pages)
        state.flagged_visual_pages = sorted(prev_flagged | set(flagged_pages))
        save_job_state(ws_dir, state)

        return qa_report
    finally:
        doc.close()
        cleaned_doc.close()
        if ref_doc is not None:
            ref_doc.close()
