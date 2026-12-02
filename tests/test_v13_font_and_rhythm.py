from __future__ import annotations

import json
from pathlib import Path

import pymupdf as fitz

from vietsub_kit.cleaner import clean_pdf_pages
from vietsub_kit.cli import main as cli_main
from vietsub_kit.models import BBoxPt, PageInfo, TextBlockRecord
from vietsub_kit.typesetter import FontRegistry, render_localized_pages
from vietsub_kit.workspace import create_or_load_workspace, get_bundled_root


def _fonts_dir() -> Path:
    return get_bundled_root() / "fonts"


def test_single_family_font_engine_uses_only_bevietnampro_variants() -> None:
    reg = FontRegistry(_fonts_dir())

    blocks_and_expected = [
        (
            TextBlockRecord(
                block_id="B1",
                str_id="S1",
                page_number=1,
                category="BODY",
                source_text="Regular text",
                bbox_pt=BBoxPt(10, 10, 100, 12),
                font_name="TimesNewRoman",
                font_size_pt=10.0,
                is_serif=True,
                is_bold=False,
                is_italic=False,
            ),
            "sans_regular",
            "BeVietnamPro-Regular.ttf",
        ),
        (
            TextBlockRecord(
                block_id="B2",
                str_id="S2",
                page_number=1,
                category="HEADING",
                source_text="ACTION PHASE",
                bbox_pt=BBoxPt(10, 30, 120, 18),
                font_name="Oswald-CondensedBold",
                font_size_pt=16.0,
                is_serif=False,
                is_bold=True,
                is_italic=False,
            ),
            "sans_bold",
            "BeVietnamPro-Bold.ttf",
        ),
        (
            TextBlockRecord(
                block_id="B3",
                str_id="S3",
                page_number=1,
                category="BODY",
                source_text="Flavor quote",
                bbox_pt=BBoxPt(10, 55, 100, 12),
                font_name="MinionPro-Italic",
                font_size_pt=10.0,
                is_serif=True,
                is_bold=False,
                is_italic=True,
            ),
            "sans_italic",
            "BeVietnamPro-Italic.ttf",
        ),
        (
            TextBlockRecord(
                block_id="B4",
                str_id="S4",
                page_number=1,
                category="BODY",
                source_text="Important emphasis",
                bbox_pt=BBoxPt(10, 75, 100, 12),
                font_name="Helvetica-BoldOblique",
                font_size_pt=10.0,
                is_serif=False,
                is_bold=True,
                is_italic=True,
            ),
            "sans_bold_italic",
            "BeVietnamPro-BoldItalic.ttf",
        ),
    ]

    for blk, expected_key, expected_file in blocks_and_expected:
        key = reg.select_key(blk, blk.source_text)
        assert key == expected_key
        assert reg.get_path(key).name == expected_file


def test_light_heading_on_dark_ribbon_auto_centers_vertically(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Ribbon_Heading.pdf"
    doc = fitz.open()
    p = doc.new_page(width=420.0, height=300.0)
    # Bright parchment page background
    bg = p.new_shape()
    bg.draw_rect(p.rect)
    bg.finish(fill=(0.95, 0.92, 0.85))
    bg.commit()
    # Dark teal ribbon bar: y = 100 .. 124 (center_y = 112.0, height = 24.0)
    bar = p.new_shape()
    bar.draw_rect(fitz.Rect(30.0, 100.0, 320.0, 124.0))
    bar.finish(color=(0.12, 0.25, 0.30), fill=(0.12, 0.25, 0.30))
    bar.commit()
    # English heading slightly high inside the ribbon (y = 100.5..112.5)
    p.insert_text((42.0, 111.0), "OVERVIEW", fontsize=11.0, fontname="hebo", color=(1.0, 1.0, 1.0))
    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    pages = [PageInfo(page_number=1, width_pt=420.0, height_pt=300.0, page_kind="VECTOR")]
    blocks = [
        TextBlockRecord(
            block_id="P01_B001",
            str_id="S0001",
            page_number=1,
            category="HEADING",
            source_text="OVERVIEW",
            bbox_pt=BBoxPt(x=42.0, y=100.5, width=90.0, height=11.5),
            font_name="Helvetica-Bold",
            font_size_pt=11.0,
            color_hex="#FFFFFF",
            is_bold=True,
            alignment="left",
            needs_stroke_halo=False,
        )
    ]
    (ws_dir / "01_Page_Analysis.json").write_text(
        json.dumps({"pages": [pg.to_dict() for pg in pages]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (ws_dir / "layout_boxes.json").write_text(
        json.dumps({"blocks": [b.to_dict() for b in blocks]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (ws_dir / "translations_map.json").write_text(
        json.dumps({"S0001": "TỔNG QUAN ẤN ĐỊNH"}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    cleaned = clean_pdf_pages(pdf_path, ws_dir)
    qa = render_localized_pages(cleaned, ws_dir, _fonts_dir())

    rep = qa["pages"][0]["blocks"][0]
    assert rep["font_key"] == "sans_bold"
    rb = rep["rendered_bbox"]
    # Ribbon is y=100..124 (center 112). Centered 11pt text should sit cleanly inside y=104..120
    # rather than hugging top y=100.5 where uppercase Vietnamese diacritics clip into parchment!
    assert rb["y"] >= 103.5, f"Heading was not centered inside dark ribbon: {rb}"
    assert (rb["y"] + rb["height"]) <= 122.5, f"Heading overflowed ribbon bottom: {rb}"


def test_doctor_checks_all_four_bevietnampro_styles(capsys) -> None:
    rc = cli_main(["doctor"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "OK"
    assert out["fonts_ok"] is True
    assert out.get("single_family_fonts") == [
        "BeVietnamPro-Regular.ttf",
        "BeVietnamPro-Bold.ttf",
        "BeVietnamPro-Italic.ttf",
        "BeVietnamPro-BoldItalic.ttf",
    ]


def test_column_gutter_blocks_cross_column_icon_merge(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))
    from vietsub_kit.extractor import extract_pdf

    pdf_path = tmp_path / "Two_Column_Gutter.pdf"
    doc = fitz.open()
    p = doc.new_page(width=595.0, height=400.0)

    # Left column x = 45..268 (4 full-width lines so x1 ~ 265)
    left_lines = [
        "Left column first line stretches across the column width",
        "Left column second line stretches right up to the gutter",
        "Left column third line stretches across the column width",
        "Left column fourth line ends cleanly at the right edge.",
    ]
    for idx, txt in enumerate(left_lines):
        p.insert_text((45.0, 80.0 + idx * 14.0), txt, fontsize=10.0, fontname="helv")

    # Right column x = 305..545 (clean 18pt gutter between x=287 and x=305)
    # Put a 12x12pt icon right at the start of line 2 in the right column (x=305..317)
    p.insert_text((305.0, 80.0), "Right column first line of text here.", fontsize=10.0, fontname="helv")
    badge = p.new_shape()
    badge.draw_circle((311.0, 91.0), 6.0)
    badge.finish(color=(0.1, 0.2, 0.5), fill=(0.85, 0.65, 0.15))
    badge.commit()
    p.insert_text((321.0, 94.0), "Right column second line with icon.", fontsize=10.0, fontname="helv")
    p.insert_text((305.0, 108.0), "Right column third line continues here.", fontsize=10.0, fontname="helv")
    p.insert_text((305.0, 122.0), "Right column fourth line ends cleanly.", fontsize=10.0, fontname="helv")
    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    extract_pdf(pdf_path, ws_dir)
    blocks = [
        TextBlockRecord.from_dict(b)
        for b in json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    ]

    for b in blocks:
        assert not ("Left column" in b.source_text and "Right column" in b.source_text), (
            f"Cross-column merge leaked across gutter: {b.source_text}"
        )


def test_paragraph_merges_across_orig_block_and_tall_icon_indent(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))
    from vietsub_kit.extractor import extract_pdf

    pdf_path = tmp_path / "Tall_Icon_Paragraph.pdf"
    doc = fitz.open()
    p = doc.new_page(width=450.0, height=300.0)

    # Tall 22x22pt badge at top-left of paragraph (x=45..67, y=72..94)
    badge = p.new_shape()
    badge.draw_rect(fitz.Rect(45.0, 72.0, 67.0, 94.0))
    badge.finish(color=(0.2, 0.1, 0.1), fill=(0.75, 0.2, 0.2))
    badge.commit()

    # Line 1 & Line 2 indented to x=74 beside the 22pt badge; Line 3 returns to x=45
    p.insert_text((74.0, 82.0), "This rule starts right next to a tall badge", fontsize=10.0, fontname="helv")
    p.insert_text((74.0, 96.0), "and wraps its second line beside the icon", fontsize=10.0, fontname="helv")
    p.insert_text((45.0, 110.0), "before returning cleanly to full column width.", fontsize=10.0, fontname="helv")
    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    extract_pdf(pdf_path, ws_dir)
    blocks = [
        TextBlockRecord.from_dict(b)
        for b in json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    ]

    merged = [b for b in blocks if "This rule starts" in b.source_text]
    assert len(merged) == 1
    blk = merged[0]
    assert "wraps its second line" in blk.source_text
    assert "full column width." in blk.source_text
    assert 12.5 <= blk.line_pitch_pt <= 15.5


def test_optical_font_size_and_native_line_pitch_and_independent_icon_scale(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))
    from vietsub_kit.extractor import extract_pdf

    pdf_path = tmp_path / "Pitch_And_Icon_Scale.pdf"
    doc = fitz.open()
    p = doc.new_page(width=460.0, height=340.0)
    # 3 lines with explicit generous 15.5pt line pitch (10pt Helvetica)
    p.insert_text((45.0, 80.0), "Line one explains how to spend", fontsize=10.0, fontname="helv")
    p.insert_text((45.0, 95.5), "your resources on turn two and", fontsize=10.0, fontname="helv")
    p.insert_text((45.0, 111.0), "draw extra cards at round end.", fontsize=10.0, fontname="helv")

    # Separate block with an inline 15x15pt icon
    p.insert_text((45.0, 165.0), "Pay 2 ", fontsize=10.0, fontname="helv")
    coin = p.new_shape()
    coin.draw_circle((84.0, 161.0), 7.5)
    coin.finish(color=(0.3, 0.2, 0.0), fill=(0.95, 0.80, 0.10))
    coin.commit()
    p.insert_text((95.0, 165.0), " to advance one step.", fontsize=10.0, fontname="helv")
    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    extract_pdf(pdf_path, ws_dir)
    blocks = [
        TextBlockRecord.from_dict(b)
        for b in json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    ]

    para_blk = next(b for b in blocks if "Line one explains" in b.source_text)
    icon_blk = next(b for b in blocks if "[ICON_" in b.source_text)
    assert 14.5 <= para_blk.line_pitch_pt <= 16.5
    assert para_blk.optical_font_size_pt > 0.0

    tmap = json.loads((ws_dir / "translations_map.json").read_text(encoding="utf-8"))
    tmap[para_blk.str_id] = (
        "Dòng một giải thích cách dùng tài nguyên của bạn trong lượt hai và rút thêm bài khi kết thúc vòng."
    )
    tok = icon_blk.inline_icons[0].token
    tmap[icon_blk.str_id] = f"Trả 2 {tok} để tiến thêm một bước."
    (ws_dir / "translations_map.json").write_text(
        json.dumps(tmap, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    # Force prose font_scale=0.80 on icon block -> icon MUST keep ~1.0x size, not shrink to 0.80x!
    (ws_dir / "layout_overrides.json").write_text(
        json.dumps({icon_blk.block_id: {"font_scale": 0.80}}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    cleaned = clean_pdf_pages(pdf_path, ws_dir)
    qa = render_localized_pages(cleaned, ws_dir, _fonts_dir())
    rep_by_id = {b["block_id"]: b for b in qa["pages"][0]["blocks"]}

    para_lines = rep_by_id[para_blk.block_id]["rendered_line_rects"]
    assert len(para_lines) >= 2
    rendered_pitch = para_lines[1]["y"] - para_lines[0]["y"]
    assert rendered_pitch >= 14.0, f"Expected native line pitch ~15.5pt, got {rendered_pitch}"

    # Verify placed inline icon kept >= 92% of its original width despite 0.80 font_scale
    with fitz.open(ws_dir / "localized_draft.pdf") as ldoc:
        imgs = [info for info in ldoc[0].get_image_info(xrefs=True) if info.get("bbox")]
        icon_imgs = [
            info
            for info in imgs
            if 10.0 <= (info["bbox"][2] - info["bbox"][0]) <= 24.0
            and abs(info["bbox"][1] - icon_blk.bbox_pt.y) <= 15.0
        ]
        assert icon_imgs, "Expected inline icon image on localized_draft.pdf"
        placed_w = icon_imgs[0]["bbox"][2] - icon_imgs[0]["bbox"][0]
        assert placed_w >= icon_blk.inline_icons[0].width_pt * 0.92, (
            f"Inline icon shrank with prose font_scale: placed_w={placed_w}, orig={icon_blk.inline_icons[0].width_pt}"
        )


def test_legacy_layout_boxes_without_v13_fields_load_cleanly() -> None:
    legacy_payload = {
        "block_id": "P01_B001",
        "str_id": "S0001",
        "page_number": 1,
        "category": "BODY",
        "source_text": "Legacy block",
        "bbox_pt": {"x": 10.0, "y": 20.0, "width": 100.0, "height": 14.0},
    }
    rec = TextBlockRecord.from_dict(legacy_payload)
    assert rec.line_pitch_pt == 0.0
    assert rec.optical_font_size_pt == 0.0
    assert rec.section_path == ""
