from __future__ import annotations

import io
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pymupdf as fitz
from PIL import Image, ImageDraw

from vietsub_kit.models import BBoxPt, InlineIconRef, JobState, PageInfo, TextBlockRecord
from vietsub_kit.workspace import get_bundled_root, save_job_state

ICON_TOKEN_RE = re.compile(r"(\[ICON_[A-Za-z0-9_.-]+\])")
DOT_LEADER_SPLIT_RE = re.compile(r"^(.*?\S)\s*(?:\.\s*){3,}(\S.*)$")
AUTO_FIT_SCALES: tuple[float, ...] = (1.00, 0.96, 0.92, 0.88, 0.84)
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
    """Loads and caches bundled OFL Vietnamese-complete TTF fonts."""

    FONT_FILES = {
        "sans_regular": "BeVietnamPro-Regular.ttf",
        "sans_bold": "BeVietnamPro-Bold.ttf",
        "sans_italic": "BeVietnamPro-Italic.ttf",
        "serif_regular": "Lora-Regular.ttf",
        "serif_italic": "Lora-Italic.ttf",
        "display_bold": "Oswald-Bold.ttf",
    }

    def __init__(self, fonts_dir: Path) -> None:
        self.fonts_dir = Path(fonts_dir)
        self.fallback_dir = get_bundled_root() / "fonts"
        self._paths: dict[str, Path] = {}
        self._fonts: dict[str, fitz.Font] = {}

        for key, filename in self.FONT_FILES.items():
            candidate = self.fonts_dir / filename
            if not candidate.exists():
                candidate = self.fallback_dir / filename
            if not candidate.exists():
                raise FileNotFoundError(f"Bundled Vietnamese font missing: {filename} (searched {self.fonts_dir})")
            self._paths[key] = candidate
            self._fonts[key] = fitz.Font(fontfile=str(candidate))

    def select_key(self, block: TextBlockRecord, target_text: str) -> str:
        plain = ICON_TOKEN_RE.sub("", target_text)
        letters = [ch for ch in plain if ch.isalpha()]
        upper_ratio = (sum(1 for ch in letters if ch.isupper()) / len(letters)) if letters else 0.0
        is_all_caps = len(letters) >= 3 and upper_ratio >= 0.78

        fname_low = block.font_name.lower()
        cat_low = block.category.lower()

        is_condensed_hint = any(
            kw in fname_low for kw in ("oswald", "condensed", "narrow", "bebas", "anton", "impact", "display")
        )
        is_heading_cat = cat_low in {"heading", "title", "banner", "header", "display", "section_header"}

        if is_condensed_hint or (is_all_caps and (is_heading_cat or block.font_size_pt >= 13.0 or block.is_bold)):
            if not block.is_serif or is_condensed_hint or is_heading_cat:
                return "display_bold"

        if block.is_serif:
            return "serif_italic" if block.is_italic else "serif_regular"

        if block.is_bold:
            return "sans_bold"
        if block.is_italic:
            return "sans_italic"
        return "sans_regular"

    def get_font(self, key: str) -> fitz.Font:
        return self._fonts[key]

    def get_path(self, key: str) -> Path:
        return self._paths[key]

    def register_on_page(self, page: fitz.Page, key: str) -> str:
        alias = f"VS_{key}"
        page.insert_font(fontname=alias, fontfile=str(self._paths[key]))
        return alias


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
) -> tuple[float, float, str]:
    """Safely expand tight single-line English bboxes (condensed headings, bullets, dates, page numbers)
    into available column whitespace without colliding with adjacent blocks or mockup zones."""
    bb = block.bbox_pt
    orig_x, orig_w = bb.x, bb.width

    if abs(block.rotation_deg) > 1.0 or "\n" in target_text:
        return orig_x, orig_w, align
    if bb.height > block.font_size_pt * 1.65:
        return orig_x, orig_w, align

    # Measure required single-line width at scale=1.0
    atoms = _tokenize_paragraph(target_text.strip(), font, block.font_size_pt, 1.0, icon_lookup)
    space_w = float(font.text_length(" ", fontsize=block.font_size_pt))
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

    # Clip tightly against any same-row text block or protected mockup zone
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

    # Detect column-centered headings whose original alignment fell back to left
    eff_align = align
    if eff_align == "left" and (block.font_size_pt >= 12.0 or block.category.upper() == "HEADING"):
        if col_bounds is not None:
            col_cx = (col_bounds[0] + col_bounds[1]) * 0.5
            if orig_x >= col_bounds[0] + 16.0 and abs(blk_cx - col_cx) <= 14.0:
                eff_align = "center"
        elif orig_x > page_w * 0.12 and abs(blk_cx - page_w * 0.5) <= page_w * 0.06:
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
    icon_pad = 1.2 if (prev_atom.kind == "icon" or curr_atom.kind == "icon") else 0.0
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
) -> tuple[list[WrappedLine], bool]:
    """Wrap Unicode words and [ICON_...] tokens into lines, returning (lines, has_horizontal_overflow)."""
    space_w = float(font.text_length(" ", fontsize=fontsize))
    lines: list[WrappedLine] = []
    horiz_overflow = False

    paragraphs = target_text.replace("\r\n", "\n").split("\n")
    for para in paragraphs:
        stripped = para.strip()
        if not stripped:
            lines.append(WrappedLine(atoms=[], width_pt=0.0, is_paragraph_end=True))
            continue

        atoms = _tokenize_paragraph(stripped, font, fontsize, icon_scale, icon_lookup)
        if not atoms:
            lines.append(WrappedLine(atoms=[], width_pt=0.0, is_paragraph_end=True))
            continue

        curr_atoms: list[LayoutAtom] = []
        curr_w = 0.0

        for atom in atoms:
            if atom.width_pt > max_line_width:
                horiz_overflow = True

            if not curr_atoms:
                curr_atoms.append(atom)
                curr_w = atom.width_pt
                continue

            gap = _gap_before_atom(curr_atoms[-1], atom, space_w)
            if curr_w + gap + atom.width_pt <= max_line_width:
                curr_atoms.append(atom)
                curr_w += gap + atom.width_pt
            else:
                lines.append(WrappedLine(atoms=curr_atoms, width_pt=curr_w, is_paragraph_end=False))
                curr_atoms = [atom]
                curr_w = atom.width_pt

        if curr_atoms:
            lines.append(WrappedLine(atoms=curr_atoms, width_pt=curr_w, is_paragraph_end=True))

    return lines, horiz_overflow


def _compute_wrapped_height(lines: list[WrappedLine], fontsize: float) -> float:
    if not lines:
        return 0.0
    line_height = fontsize * LINE_HEIGHT_RATIO
    max_icon_first = max((a.height_pt for a in lines[0].atoms if a.kind == "icon"), default=0.0)
    if len(lines) == 1:
        return max(fontsize * 1.15, max_icon_first)
    return (len(lines) - 1) * line_height + max(fontsize * 1.18, max_icon_first)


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

    icon_lookup = dict(global_icons)
    for ic in block.inline_icons:
        icon_lookup[ic.token] = ic

    align = str(explicit_align or block.alignment or "left").strip().lower()

    has_manual_geom = (explicit_width_pt is not None) or (abs(width_delta_pt) > 0.01) or (abs(dx_pt) > 0.01)
    if not has_manual_geom and page_blocks is not None:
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

    flow_w = eff_h if is_vertical_banner else eff_w
    flow_h = eff_w if is_vertical_banner else eff_h
    max_line_w = flow_w * WRAP_WIDTH_SLACK
    max_box_h = flow_h * HEIGHT_FIT_SLACK

    fit_scales = (
        (1.00, 0.96, 0.92, 0.88, 0.84, 0.78, 0.72, 0.66)
        if (is_rotated and not is_vertical_banner)
        else AUTO_FIT_SCALES
    )

    # Re-synthesize dot-leader counts dynamically for Index / TOC rows so wider Vietnamese fonts stay on 1 crisp line
    dot_match = None if "\n" in target_text else DOT_LEADER_SPLIT_RE.match(target_text.strip())
    effective_target_text = target_text

    chosen_scale = fit_scales[-1]
    chosen_lines: list[WrappedLine] = []
    chosen_fs = max(4.5, block.font_size_pt * user_font_scale * chosen_scale)
    chosen_h = 0.0
    overflow = True

    for scale in fit_scales:
        fs = max(4.5, block.font_size_pt * user_font_scale * scale)
        icon_scale = min(1.0, user_font_scale * scale)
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
        lines, horiz_over = _wrap_text_and_icons(
            target_text=candidate_text,
            font=font,
            fontsize=fs,
            max_line_width=max_line_w,
            icon_scale=icon_scale,
            icon_lookup=icon_lookup,
        )
        total_h = _compute_wrapped_height(lines, fs)
        chosen_scale = scale
        chosen_lines = lines
        chosen_fs = fs
        chosen_h = total_h
        if total_h <= max_box_h and not horiz_over:
            overflow = False
            break

    line_height = chosen_fs * LINE_HEIGHT_RATIO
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
        if len(chosen_lines) == 1 and align == "center" and eff_h > chosen_fs * 1.4:
            local_top = eff_y + max(0.0, (eff_h - chosen_h) * 0.5)
        else:
            local_top = eff_y

    baseline_0 = local_top + chosen_fs * 0.90
    word_placements: list[tuple[float, float, str]] = []
    icon_placements: list[tuple[fitz.Rect, Path]] = []

    rendered_min_x = local_left + flow_w
    rendered_max_x = local_left

    for line_idx, wline in enumerate(chosen_lines):
        if not wline.atoms:
            continue
        baseline_y = baseline_0 + line_idx * line_height

        extra_space = 0.0
        if align == "center":
            cursor_x = local_left + (flow_w - wline.width_pt) * 0.5
        elif align == "right":
            cursor_x = local_left + (flow_w - wline.width_pt)
        elif align == "justify" and not wline.is_paragraph_end and wline.width_pt < flow_w:
            space_slots = sum(1 for idx, a in enumerate(wline.atoms) if idx > 0 and a.space_before)
            if space_slots >= 2:
                candidate_extra = (flow_w - wline.width_pt) / space_slots
                if candidate_extra <= space_w * 1.25:
                    extra_space = candidate_extra
            cursor_x = local_left
        else:
            cursor_x = local_left

        rendered_min_x = min(rendered_min_x, cursor_x)

        # Group contiguous words between icons so TextWriter emits clean multi-word runs
        run_text_parts: list[str] = []
        run_start_x = cursor_x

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
            else:
                if run_text_parts:
                    word_placements.append((run_start_x, baseline_y, "".join(run_text_parts)))
                    run_text_parts = []

                cursor_x += gap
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
    else:
        rendered_bbox = BBoxPt(
            x=rendered_min_x,
            y=local_top,
            width=max(4.0, rendered_max_x - rendered_min_x),
            height=max(4.0, chosen_h),
        )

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
        "source_bbox": block.bbox_pt,
    }


def _detect_block_collisions(block_reports: list[dict[str, Any]]) -> list[tuple[str, str]]:
    collisions: list[tuple[str, str]] = []
    n = len(block_reports)
    for i in range(n):
        rb_i: BBoxPt = block_reports[i]["rendered_bbox"]
        sb_i: BBoxPt = block_reports[i]["source_bbox"]
        for j in range(i + 1, n):
            rb_j: BBoxPt = block_reports[j]["rendered_bbox"]
            sb_j: BBoxPt = block_reports[j]["source_bbox"]
            if rb_i.intersects(rb_j, padding=-1.5):
                # Ignore if original publisher boxes already overlapped AND neither grew outside its box
                originally_overlapping = sb_i.intersects(sb_j, padding=-1.0)
                stayed_inside = sb_i.contains(rb_i, tolerance=2.5) and sb_j.contains(rb_j, tolerance=2.5)
                if not (originally_overlapping and stayed_inside):
                    collisions.append((block_reports[i]["block_id"], block_reports[j]["block_id"]))
    return collisions


def _save_flagged_comparison_webp(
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

    sx = pix_right.width / loc_page.rect.width
    sy = pix_right.height / loc_page.rect.height
    draw = ImageDraw.Draw(img_right)
    for bbox in flagged_rects:
        x0 = (bbox.x - loc_page.rect.x0) * sx
        y0 = (bbox.y - loc_page.rect.y0) * sy
        x1 = (bbox.x1 - loc_page.rect.x0) * sx
        y1 = (bbox.y1 - loc_page.rect.y0) * sy
        draw.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], outline=(225, 45, 45), width=2)

    gap = 12
    canvas_w = img_left.width + gap + img_right.width
    canvas_h = max(img_left.height, img_right.height)
    canvas = Image.new("RGB", (canvas_w, canvas_h), (36, 38, 42))
    canvas.paste(img_left, (0, 0))
    canvas.paste(img_right, (img_left.width + gap, 0))
    canvas.save(out_webp, format="WEBP", quality=80)


def render_localized_pages(
    cleaned_pdf: Path,
    ws_dir: Path,
    fonts_dir: Path,
    page_numbers: list[int] | None = None,
) -> dict[str, Any]:
    """Typeset Vietnamese translations & dynamic inline icons onto cleaned_pdf with geometric QA."""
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

        for doc_idx, pno in enumerate(doc_page_numbers):
            if requested_set is not None and pno not in requested_set:
                continue

            if preserve_unrequested:
                # Replace only this page with a fresh cleaned page so all other already-typeset pages stay intact!
                doc.delete_page(doc_idx)
                doc.insert_pdf(cleaned_doc, from_page=doc_idx, to_page=doc_idx, start_at=doc_idx)

            page = doc[doc_idx]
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
            for blk in active_page_blks:
                ov = overrides_map.get(blk.block_id, {})
                custom_txt = ov.get("custom_text")
                if custom_txt is not None and str(custom_txt).strip() != "":
                    target_text = str(custom_txt)
                elif blk.str_id in translations_map and str(translations_map[blk.str_id]).strip() != "":
                    target_text = str(translations_map[blk.str_id])
                elif blk.auto_locked and blk.locked_translation.strip() != "":
                    target_text = blk.locked_translation
                else:
                    target_text = blk.source_text

                if not target_text.strip():
                    continue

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
                )
                block_reports.append(rep)
                total_blocks_rendered += 1

            collisions = _detect_block_collisions(block_reports)
            collided_ids = {bid for pair in collisions for bid in pair}

            offending_rects: list[BBoxPt] = []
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
                    }
                )

            is_auto_pass = (not any_low_scale) and (not any_overflow) and (len(collisions) == 0)
            rendered_pages.append(pno)

            comp_webp_str = ""
            if is_auto_pass:
                status_label = "AUTO_VISUAL_PASS"
                auto_pass_pages.append(pno)
            else:
                status_label = "FLAGGED_FOR_VISION_QA"
                flagged_pages.append(pno)
                comp_path = ws_dir / "comparisons" / f"flagged_page_{pno:03d}.webp"
                ref_idx = (pno - 1) if (ref_doc is not None and len(ref_doc) >= pno and len(ref_doc) != len(doc)) else doc_idx
                ref_page = ref_doc[min(ref_idx, len(ref_doc) - 1)] if ref_doc is not None else page
                _save_flagged_comparison_webp(ref_page, page, comp_path, offending_rects)
                comp_webp_str = str(comp_path)

            page_reports.append(
                {
                    "page_number": pno,
                    "status": status_label,
                    "min_scale": round(min_scale_on_page, 3),
                    "overflow_count": sum(1 for b in serialized_blocks if b["overflow"]),
                    "collision_pairs": [list(pair) for pair in collisions],
                    "comparison_webp": comp_webp_str,
                    "blocks": serialized_blocks,
                }
            )

        draft_path = ws_dir / "localized_draft.pdf"
        doc.save(draft_path, garbage=3, deflate=True)

        qa_report = {
            "localized_pdf": str(draft_path),
            "draft_pdf": str(draft_path),
            "rendered_pages": rendered_pages,
            "auto_pass_pages": auto_pass_pages,
            "flagged_pages": flagged_pages,
            "flagged_visual_pages": flagged_pages,
            "total_blocks_rendered": total_blocks_rendered,
            "pages": page_reports,
        }
        qa_report_path = ws_dir / "06_Visual_QA_Report.json"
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
