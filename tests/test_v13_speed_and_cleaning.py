from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
import pymupdf as fitz
from PIL import Image

from vietsub_kit.cleaner import clean_pdf_pages
from vietsub_kit.extractor import extract_pdf
from vietsub_kit.inline_icons import _clean_alpha_corners, collect_page_small_graphics
from vietsub_kit.models import BBoxPt, InlineIconRef, PageInfo, TextBlockRecord
from vietsub_kit.typesetter import render_localized_pages
from vietsub_kit.visual_qa import audit_page_visual_layout, verify_workspace_layout
from vietsub_kit.workspace import create_or_load_workspace, get_bundled_root


def _fonts_dir() -> Path:
    return get_bundled_root() / "fonts"


def test_inline_icon_filters_corners_and_cleans_textured_parchment_alpha() -> None:
    # 1. Textured parchment background (RGB varies by ~22 across corners/border, defeating old spread<=12 & loDiff=8)
    h, w = 48, 48
    rng = np.random.default_rng(42)
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    base_parchment = np.array([232, 220, 194], dtype=np.int16)
    noise = rng.integers(-11, 12, size=(h, w, 3))
    rgba[:, :, :3] = np.clip(base_parchment + noise, 0, 255).astype(np.uint8)
    rgba[:, :, 3] = 255
    # Make corners intentionally differ by >16 so old rgb_spread<=12 rejects cleaning
    rgba[0, 0, :3] = [220, 208, 182]
    rgba[0, w - 1, :3] = [242, 230, 204]
    # Draw crisp circular dark-red medallion in center (radius 13)
    yy, xx = np.ogrid[:h, :w]
    medallion = ((yy - 24) ** 2 + (xx - 24) ** 2) <= 13**2
    rgba[medallion, :3] = [150, 35, 30]
    # Draw a stray dark "(" parenthesis sliver at left edge x=0..1, y=14..34
    rgba[14:34, 0:2, :3] = [20, 20, 20]

    cleaned = _clean_alpha_corners(rgba)
    assert cleaned[0, 0, 3] == 0
    assert cleaned[h - 1, w - 1, 3] == 0
    assert cleaned[24, 24, 3] == 255
    # Stray left-border parenthesis sliver must be trimmed away
    assert int(np.max(cleaned[14:34, 0:2, 3])) == 0

    # 2. Corner page-border ornaments must NOT be collected as inline icons
    doc = fitz.open()
    p = doc.new_page(width=500.0, height=700.0)
    corner = p.new_shape()
    corner.draw_rect(fitz.Rect(4.0, 4.0, 18.0, 18.0))
    corner.finish(color=(0.3, 0.2, 0.1), fill=(0.6, 0.4, 0.2))
    corner.commit()
    mid_icon = p.new_shape()
    mid_icon.draw_circle((140.0, 220.0), 7.0)
    mid_icon.finish(color=(0.1, 0.1, 0.1), fill=(0.8, 0.7, 0.1))
    mid_icon.commit()
    small = collect_page_small_graphics(p)
    doc.close()

    assert not any(b.x < 20.0 and b.y < 20.0 for b in small), f"Corner ornament leaked into icons: {small}"
    assert any(abs(b.x - 133.0) <= 2.0 and abs(b.y - 213.0) <= 2.0 for b in small)


def test_cleaner_erases_solid_icon_footprint_and_vector_text_grazing_art_box(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    # Create a textured parchment background image + an illustration image (0 internal PDF text!)
    rng = np.random.default_rng(7)
    bg_arr = np.clip(234 + rng.integers(-9, 10, size=(300, 420, 3)), 0, 255).astype(np.uint8)
    bg_buf = io.BytesIO()
    Image.fromarray(bg_arr).save(bg_buf, format="PNG")

    art_arr = np.full((120, 120, 3), (45, 95, 130), dtype=np.uint8)
    art_buf = io.BytesIO()
    Image.fromarray(art_arr).save(art_buf, format="PNG")

    pdf_path = tmp_path / "Solid_Icon_And_Art_Edge.pdf"
    doc = fitz.open()
    p = doc.new_page(width=420.0, height=300.0)
    p.insert_image(p.rect, stream=bg_buf.getvalue())
    # Pure raster art illustration at x=188..318, y=60..180 (area = 15,600 pt^2, NO internal PDF text)
    p.insert_image(fitz.Rect(188.0, 60.0, 318.0, 180.0), stream=art_buf.getvalue())
    # Prose line whose tail word "if" overlaps x=186..204 inside the art bbox left margin
    p.insert_text((45.0, 100.0), "Place one servant on a ship only if", fontsize=10.0, fontname="helv")

    # Line below with a solid filled 20x20pt crimson square badge at x=95..115, y=195..215
    p.insert_text((45.0, 208.0), "Gain 1 ", fontsize=10.0, fontname="helv")
    sq = p.new_shape()
    sq.draw_rect(fitz.Rect(95.0, 195.0, 115.0, 215.0))
    sq.finish(color=(0.55, 0.1, 0.1), fill=(0.55, 0.1, 0.1))
    sq.commit()
    p.insert_text((120.0, 208.0), " immediately.", fontsize=10.0, fontname="helv")
    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    extract_pdf(pdf_path, ws_dir)
    analysis = json.loads((ws_dir / "01_Page_Analysis.json").read_text(encoding="utf-8"))
    # Zero-text raster illustration on a vector page belongs in graphic_obstacles, NOT protected_mockup_zones
    assert analysis["pages"][0]["protected_mockup_zones"] == []
    assert len(analysis["pages"][0]["graphic_obstacles"]) >= 1
    cleaned_pdf = clean_pdf_pages(pdf_path, ws_dir)

    with fitz.open(cleaned_pdf) as cdoc:
        cp = cdoc[0]
        # Tail "if" MUST be completely erased from vector text layer
        remaining_txt = cp.get_text("text").strip()
        assert "if" not in remaining_txt, f"Residual text leaked on art boundary: {remaining_txt!r}"
        # Solid 20x20pt badge interior MUST be erased cleanly (no crimson center pixels left behind!)
        pix = cp.get_pixmap(dpi=150, clip=fitz.Rect(98.0, 198.0, 112.0, 212.0), alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        mean_rgb = arr.mean(axis=(0, 1))
        # Crimson was RGB ~(140, 25, 25); cleaned parchment should have high G & B (> 180)
        assert mean_rgb[1] > 180.0 and mean_rgb[2] > 170.0, f"Solid icon left ghost center: {mean_rgb}"


def test_parallel_extract_and_clean_preserve_deterministic_order(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Parallel_10Pages.pdf"
    doc = fitz.open()
    for pno in range(1, 11):
        p = doc.new_page(width=420.0, height=300.0)
        p.insert_text((40.0, 60.0), f"CHAPTER {pno}", fontsize=15.0, fontname="hebo")
        p.insert_text((40.0, 100.0), f"Rule body text for page {pno} stays ordered.", fontsize=10.0, fontname="helv")
    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    summary = extract_pdf(pdf_path, ws_dir)
    assert summary["processed_pages"] == 10

    analysis = json.loads((ws_dir / "01_Page_Analysis.json").read_text(encoding="utf-8"))
    assert [pg["page_number"] for pg in analysis["pages"]] == list(range(1, 11))

    blocks = [
        TextBlockRecord.from_dict(b)
        for b in json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    ]
    chapters = [b for b in blocks if b.source_text.startswith("CHAPTER ")]
    assert [c.source_text for c in chapters] == [f"CHAPTER {i}" for i in range(1, 11)]
    assert [c.page_number for c in chapters] == list(range(1, 11))

    cleaned = clean_pdf_pages(pdf_path, ws_dir)
    with fitz.open(cleaned) as cdoc:
        assert len(cdoc) == 10
        for idx in range(10):
            assert cdoc[idx].get_text("text").strip() == ""


def test_verify_layout_uses_fresh_render_cache_and_invalidates_on_edit(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Cache_Test.pdf"
    doc = fitz.open()
    p = doc.new_page(width=420.0, height=300.0)
    p.insert_text((40.0, 70.0), "Draw 2 cards and place 1 token.", fontsize=10.0, fontname="helv")
    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    extract_pdf(pdf_path, ws_dir)
    tmap = json.loads((ws_dir / "translations_map.json").read_text(encoding="utf-8"))
    for k in list(tmap.keys()):
        tmap[k] = "Rút 2 lá bài và đặt 1 token."
    if not tmap:
        boxes = json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
        tmap[boxes[0]["str_id"]] = "Rút 2 lá bài và đặt 1 token."
    (ws_dir / "translations_map.json").write_text(
        json.dumps(tmap, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    cleaned = clean_pdf_pages(pdf_path, ws_dir)
    render_localized_pages(cleaned, ws_dir, _fonts_dir())

    # Immediate verify-layout after render MUST hit fresh cache
    qa_cached = verify_workspace_layout(ws_dir)
    assert qa_cached["passed"] is True
    assert qa_cached.get("cache_hit") is True

    # Editing translations_map.json MUST invalidate cache
    tmap[next(iter(tmap.keys()))] = "Rút 2 lá bài và đặt ngay 1 token mới."
    (ws_dir / "translations_map.json").write_text(
        json.dumps(tmap, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    qa_fresh = verify_workspace_layout(ws_dir)
    assert qa_fresh.get("cache_hit") is False


def test_visual_qa_catches_line_level_collision_even_when_source_bboxes_overlap() -> None:
    doc = fitz.open()
    doc.new_page(width=400.0, height=300.0)
    doc.new_page(width=400.0, height=300.0)
    doc.new_page(width=400.0, height=300.0)
    orig, cleaned, loc = doc[0], doc[1], doc[2]

    # Two blocks whose coarse outer bboxes slightly intersect in source (e.g. L-shaped cutout),
    # while their original line_rects did NOT overlap at all!
    b1 = TextBlockRecord(
        block_id="P01_B001",
        str_id="S0001",
        page_number=1,
        category="BODY",
        source_text="Upper line",
        bbox_pt=BBoxPt(40.0, 50.0, 180.0, 35.0),
        orig_line_rects=[BBoxPt(40.0, 50.0, 180.0, 12.0), BBoxPt(40.0, 65.0, 80.0, 12.0)],
    )
    b2 = TextBlockRecord(
        block_id="P01_B002",
        str_id="S0002",
        page_number=1,
        category="BODY",
        source_text="Right caption",
        bbox_pt=BBoxPt(130.0, 68.0, 90.0, 16.0),
        orig_line_rects=[BBoxPt(130.0, 68.0, 90.0, 14.0)],
    )
    # In localized render, b1's line 2 expands rightward and collides directly with b2's line!
    reports = [
        {
            "block_id": "P01_B001",
            "str_id": "S0001",
            "font_size_pt": 10.0,
            "rendered_bbox": BBoxPt(40.0, 50.0, 175.0, 32.0),
            "rendered_line_rects": [BBoxPt(40.0, 50.0, 175.0, 12.0), BBoxPt(40.0, 68.0, 170.0, 12.0)],
            "source_bbox": b1.bbox_pt,
            "target_text": "Dòng trên\nDòng hai đè sang phải",
        },
        {
            "block_id": "P01_B002",
            "str_id": "S0002",
            "font_size_pt": 10.0,
            "rendered_bbox": BBoxPt(130.0, 68.0, 85.0, 14.0),
            "rendered_line_rects": [BBoxPt(130.0, 68.0, 85.0, 14.0)],
            "source_bbox": b2.bbox_pt,
            "target_text": "Chú thích bên phải",
        },
    ]
    pinfo = PageInfo(page_number=1, width_pt=400.0, height_pt=300.0)
    res = audit_page_visual_layout(orig, cleaned, loc, pinfo, [b1, b2], reports)
    doc.close()

    assert any(iss["code"] == "TEXT_BLOCK_COLLISION" for iss in res["issues"]), (
        f"True line-level collision was wrongly suppressed by coarse bbox overlap: {res}"
    )
