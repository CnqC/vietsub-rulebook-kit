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
