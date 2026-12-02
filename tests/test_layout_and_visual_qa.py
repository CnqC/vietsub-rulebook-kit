from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
import pymupdf as fitz
from PIL import Image

from vietsub_kit.cleaner import clean_pdf_pages
from vietsub_kit.cli import main as cli_main
from vietsub_kit.extractor import extract_pdf
from vietsub_kit.models import BBoxPt, PageInfo, TextBlockRecord
from vietsub_kit.typesetter import render_localized_pages
from vietsub_kit.visual_qa import verify_workspace_layout
from vietsub_kit.workspace import create_or_load_workspace, get_bundled_root


def _fonts_dir() -> Path:
    return get_bundled_root() / "fonts"


def test_multiline_tabbed_toc_and_occluded_master_header_end_to_end(
    tmp_path: Path, monkeypatch
) -> None:
    """Reproduce Twilight Struggle page 1:
    1) Tab-separated TOC rows (prefix + title+dots + right page num) must assemble 1:1 and render on 1 aligned line.
    2) White-box occluded master header/footer text must be filtered out and never leak onto cover.
    3) Serif uppercase heading ('RULE BOOK' -> 'SÁCH LUẬT') keeps serif style & clears author line above.
    """
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "TOC_Cover_Rulebook.pdf"
    doc = fitz.open()
    p = doc.new_page(width=612.0, height=792.0)

    # Hidden Master Page header occluded by an opaque white cover box (just like Twilight Struggle p1)
    p.insert_text((260, 35), "Hidden Master Title", fontsize=10, fontname="tiit", color=(0, 0, 0))
    p.insert_text((555, 35), "1", fontsize=10, fontname="tiro", color=(0, 0, 0))
    cover_mask = p.new_shape()
    cover_mask.draw_rect(fitz.Rect(40, 15, 580, 50))
    cover_mask.finish(color=(1, 1, 1), fill=(1, 1, 1))
    cover_mask.commit()

    # Author line closely above large Serif cover heading
    p.insert_text((225, 428), "by Jason & Ananda", fontsize=9.5, fontname="tiit", color=(0, 0, 0))
    p.insert_text((115, 488), "RULE BOOK", fontsize=56.0, fontname="tiro", color=(0, 0, 0))

    # Tab-separated 2-column TOC where dots do NOT contain the trailing page number in the same span
    # Includes an unnumbered row ("Extended Example...") with prefix_x=None!
    toc_rows = [
        ("1.", "Introduction ............................................", "2"),
        ("2.", "Components ............................................", "2"),
        ("3.", "Game Setup ............................................", "3"),
        ("4.", "Game Sequence ......................................", "3"),
        ("", "Extended Example of Play .........................", "10"),
    ]
    for idx, (num, label_dots, pno_str) in enumerate(toc_rows):
        y = 548.0 + idx * 15.0
        if num:
            p.insert_text((60.0, y), num, fontsize=10.0, fontname="tiro")
            p.insert_text((78.0, y), label_dots, fontsize=10.0, fontname="tiro")
        else:
            p.insert_text((60.0, y), label_dots, fontsize=10.0, fontname="tiro")
        p_x = 285.0 - (len(pno_str) - 1) * 5.0
        p.insert_text((p_x, y), pno_str, fontsize=10.0, fontname="tiro")

    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    extract_pdf(pdf_path, ws_dir)

    blocks = [
        TextBlockRecord.from_dict(b)
        for b in json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    ]
    all_src = [b.source_text for b in blocks]

    # 1. Occluded text MUST NOT be extracted
    assert not any("Hidden Master Title" in t for t in all_src)
    assert not any(t.strip() == "1" for t in all_src)

    # 2. All 5 TOC rows MUST be extracted individually with toc_structure
    toc_blocks = [b for b in blocks if b.category == "TOC_ROW"]
    assert len(toc_blocks) == 5
    for tb in toc_blocks:
        assert tb.toc_structure is not None
        assert tb.auto_locked is False

    # 3. Populate Vietnamese translations (including longer Vietnamese titles)
    vi_by_kw = {
        "by Jason": "của Jason & Ananda",
        "RULE BOOK": "SÁCH LUẬT",
        "Introduction": "1. Giới thiệu tổng quan .... 2",
        "Components": "2. Thành phần trò chơi .... 2",
        "Game Setup": "3. Thiết lập bàn chơi .... 3",
        "Game Sequence": "4. Trình tự ván đấu .... 3",
        "Extended Example": "Ví dụ Chơi Mở rộng .... 10",
    }
    tmap = json.loads((ws_dir / "translations_map.json").read_text(encoding="utf-8"))
    for b in blocks:
        for kw, vi in vi_by_kw.items():
            if kw in b.source_text:
                tmap[b.str_id] = vi
                break
    (ws_dir / "translations_map.json").write_text(
        json.dumps(tmap, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    cleaned = clean_pdf_pages(pdf_path, ws_dir)
    qa_render = render_localized_pages(cleaned, ws_dir, _fonts_dir())

    # Verify visual QA + CLI verify-layout both PASS with 0 errors
    layout_qa = verify_workspace_layout(ws_dir)
    assert layout_qa["passed"] is True, f"Unexpected layout errors: {layout_qa['pages'][0]['layout_issues']}"
    assert layout_qa["error_count"] == 0
    assert cli_main(["verify-layout", "--workspace", str(ws_dir)]) == 0

    # Verify every TOC row rendered on exactly 1 crisp line with aligned right page column
    rep_by_id = {b["block_id"]: b for b in qa_render["pages"][0]["blocks"]}
    toc_x1s = []
    for tb in toc_blocks:
        rep = rep_by_id[tb.block_id]
        assert rep["line_count"] == 1
        assert rep["overflow"] is False
        rb = rep["rendered_bbox"]
        toc_x1s.append(rb["x"] + rb["width"])
    assert max(toc_x1s) - min(toc_x1s) <= 3.0

    # Verify single-family font engine keeps unified BeVietnamPro across heading & author and clears author line
    heading_blk = next(b for b in blocks if "RULE BOOK" in b.source_text)
    author_blk = next(b for b in blocks if "by Jason" in b.source_text)
    assert rep_by_id[heading_blk.block_id]["font_key"] in {"sans_regular", "sans_bold"}
    assert rep_by_id[author_blk.block_id]["font_key"] in {"sans_italic", "sans_regular"}
    author_y1 = rep_by_id[author_blk.block_id]["rendered_bbox"]["y"] + rep_by_id[author_blk.block_id]["rendered_bbox"]["height"]
    heading_y0 = rep_by_id[heading_blk.block_id]["rendered_bbox"]["y"]
    assert heading_y0 >= author_y1 - 0.5


def test_runaround_flow_bands_avoid_left_and_right_icons_and_preserve_single_sentence(
    tmp_path: Path, monkeypatch
) -> None:
    """Reproduce Dune Imperium page 2 & page 6:
    1) Paragraph wrapping around a left icon (L-shape) stays 1 single block with 2 flow_bands and 0 icon overlap.
    2) Leading whitespace in large heading (' Phase 4: Makers') is trimmed so rendered text clears left icon.
    3) Single-line table cell expansion is clamped inside vertical table borders.
    """
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Dune_Runaround_Test.pdf"
    doc = fitz.open()
    p = doc.new_page(width=600.0, height=520.0)

    # Solid cream paper background
    bg = p.new_shape()
    bg.draw_rect(p.rect)
    bg.finish(fill=(0.94, 0.91, 0.85))
    bg.commit()

    # 1. Heading icon (x=20..48, y=15..43) + heading with leading space (' Phase 4: Makers')
    icon_img_buf = io.BytesIO()
    Image.new("RGB", (40, 40), (140, 75, 25)).save(icon_img_buf, format="PNG")
    p.insert_image(fitz.Rect(20, 15, 48, 43), stream=icon_img_buf.getvalue())
    p.insert_text((48.0, 38.0), " Phase 4: Makers", fontsize=24.0, fontname="hebo", color=(0.55, 0.35, 0.12))

    # 2. Faction box with left icon (x=28..84, y=90..136) and L-shaped runaround paragraph (single sentence across indent jump)
    faction_buf = io.BytesIO()
    Image.new("RGB", (60, 50), (30, 130, 60)).save(faction_buf, format="PNG")
    p.insert_image(fitz.Rect(28, 90, 84, 136), stream=faction_buf.getvalue())
    # 4 narrow lines beside icon (x=92..220) + 3 wide lines underneath icon (x=28..220)
    p.insert_text((92, 100), "The Spacing Guild", fontsize=11, fontname="helv")
    p.insert_text((92, 114), "holds a monopoly on", fontsize=11, fontname="helv")
    p.insert_text((92, 128), "foldspace travel and", fontsize=11, fontname="helv")
    p.insert_text((92, 142), "their massive", fontsize=11, fontname="helv")
    p.insert_text((28, 156), "heighliners transport troops across", fontsize=11, fontname="helv")
    p.insert_text((28, 170), "the galaxy to Dune for a steep price", fontsize=11, fontname="helv")
    p.insert_text((28, 184), "paid in precious spice melange.", fontsize=11, fontname="helv")

    # 3. Framed table cell (x=340..445, y=90..130) with narrow English label that expands in Vietnamese
    tbl = p.new_shape()
    tbl.draw_rect(fitz.Rect(340, 90, 445, 130))
    tbl.finish(color=(0.25, 0.25, 0.25), width=1.2)
    tbl.commit()
    p.insert_text((352, 112), "Conflict Cards", fontsize=10, fontname="helv")

    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    extract_pdf(pdf_path, ws_dir)

    blocks = [
        TextBlockRecord.from_dict(b)
        for b in json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    ]

    # Check leading whitespace trimmed on heading: x > 52 (clears icon x1=48!)
    h_blk = next(b for b in blocks if "Phase 4: Makers" in b.source_text)
    assert h_blk.bbox_pt.x > 52.0, f"Leading space was not trimmed: x={h_blk.bbox_pt.x}"

    # Check L-shaped paragraph stayed 1 intact block with >= 2 flow_bands avoiding icon x=28..84, y=90..136
    guild_blk = next(b for b in blocks if "Spacing Guild" in b.source_text)
    assert "heighliners transport troops" in guild_blk.source_text
    assert len(guild_blk.flow_bands) >= 2
    assert guild_blk.flow_bands[0].x >= 88.0
    assert guild_blk.flow_bands[-1].x <= 32.0

    # Translate and render
    tmap = json.loads((ws_dir / "translations_map.json").read_text(encoding="utf-8"))
    tmap[h_blk.str_id] = "Giai đoạn 4: Makers"
    tmap[guild_blk.str_id] = (
        "Spacing Guild nắm độc quyền du hành không gian với những con tàu heighliner khổng lồ "
        "vận chuyển quân lính khắp thiên hà đến Dune với cái giá đắt bằng Hương liệu."
    )
    tbl_blk = next(b for b in blocks if "Conflict Cards" in b.source_text)
    tmap[tbl_blk.str_id] = "Số Lá bài Xung đột Phía trên"
    (ws_dir / "translations_map.json").write_text(
        json.dumps(tmap, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    cleaned = clean_pdf_pages(pdf_path, ws_dir)
    render_localized_pages(cleaned, ws_dir, _fonts_dir())

    # Verify rendered PDF geometry: 0 overlap with faction icon, 0 overlap with heading icon, table cell inside [340, 445]
    with fitz.open(ws_dir / "localized_draft.pdf") as rdoc:
        rpage = rdoc[0]
        faction_icon_rect = fitz.Rect(28, 90, 84, 136)
        heading_icon_rect = fitz.Rect(20, 15, 48, 43)
        for wx0, wy0, wx1, wy1, wtxt, *_ in rpage.get_text("words"):
            wr = fitz.Rect(wx0, wy0, wx1, wy1)
            assert (wr & faction_icon_rect).get_area() < 1.0, f"Word {wtxt!r} overlapped faction icon!"
            assert (wr & heading_icon_rect).get_area() < 1.0, f"Word {wtxt!r} overlapped heading icon!"
            if wy0 >= 88 and wy1 <= 135 and wx0 >= 320:
                assert wx0 >= 339.5 and wx1 <= 445.5, f"Table word {wtxt!r} ({wr}) breached table borders [340, 445]!"

    qa = verify_workspace_layout(ws_dir)
    assert qa["passed"] is True, f"Layout QA failed: {qa['pages'][0]['layout_issues']}"


def test_visual_qa_catches_text_on_graphic_broken_toc_and_occluded_leak(
    tmp_path: Path, monkeypatch
) -> None:
    """Negative test: Visual QA MUST catch and flag (exit code 2):
    1) Text rendered on top of an embedded graphic icon (TEXT_ON_GRAPHIC_COLLISION).
    2) Broken multi-row TOC merged into 1 block (TOC_STRUCTURE_BROKEN).
    3) Leaked text rendered onto an occluded/blank region of original page (OCCLUDED_TEXT_LEAK).
    """
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Broken_Layout_Negative.pdf"
    doc = fitz.open()
    p = doc.new_page(width=500.0, height=500.0)
    bg = p.new_shape()
    bg.draw_rect(p.rect)
    bg.finish(fill=(0.96, 0.94, 0.90))
    bg.commit()

    # Graphic icon at (30, 80, 90, 130) that original text sits BESIDE, NOT on top of
    icon_buf = io.BytesIO()
    Image.new("RGB", (60, 50), (190, 30, 30)).save(icon_buf, format="PNG")
    p.insert_image(fitz.Rect(30, 80, 90, 130), stream=icon_buf.getvalue())
    p.insert_text((98, 95), "Original prose beside icon.", fontsize=11, fontname="helv")

    # Original 3-row TOC at y=250..290
    p.insert_text((40, 250), "1. Intro ........................ 2", fontsize=10, fontname="tiro")
    p.insert_text((40, 265), "2. Setup ....................... 3", fontsize=10, fontname="tiro")
    p.insert_text((40, 280), "3. Rules ....................... 4", fontsize=10, fontname="tiro")

    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")

    # Deliberately craft broken layout_boxes.json simulating pre-v1.2 bugs:
    pages = [
        PageInfo(
            page_number=1,
            width_pt=500.0,
            height_pt=500.0,
            page_kind="VECTOR",
            graphic_obstacles=[BBoxPt(x=30, y=80, width=60, height=50)],
        )
    ]
    blocks = [
        # Bug 1: Rect covers the red icon (30..90) so rendered Vietnamese stamps right over it!
        TextBlockRecord(
            block_id="P01_B001",
            str_id="S0001",
            page_number=1,
            category="BODY",
            source_text="Original prose beside icon.",
            bbox_pt=BBoxPt(x=30, y=82, width=220, height=50),
            font_size_pt=11.0,
        ),
        # Bug 2: All 3 TOC rows mashed into 1 single block!
        TextBlockRecord(
            block_id="P01_B002",
            str_id="S0002",
            page_number=1,
            category="TOC_ROW",
            source_text="1. Intro ........ 2 2. Setup ........ 3 3. Rules ........ 4",
            bbox_pt=BBoxPt(x=40, y=238, width=180, height=52),
            font_size_pt=10.0,
        ),
        # Bug 3: Leaked text placed on a completely blank/occluded spot (300..440, 20..36)
        TextBlockRecord(
            block_id="P01_B003",
            str_id="S0003",
            page_number=1,
            category="BODY",
            source_text="Leaked Master Header",
            bbox_pt=BBoxPt(x=300, y=20, width=140, height=16),
            font_size_pt=10.0,
        ),
    ]
    (ws_dir / "01_Page_Analysis.json").write_text(
        json.dumps({"pages": [pi.to_dict() for pi in pages]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (ws_dir / "layout_boxes.json").write_text(
        json.dumps({"blocks": [b.to_dict() for b in blocks]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (ws_dir / "translations_map.json").write_text(
        json.dumps(
            {
                "S0001": "Văn bản tiếng Việt bị đè trực tiếp lên hình biểu tượng đỏ ở góc trên bên trái.",
                "S0002": "1. Giới thiệu ........ 2 2. Thiết lập ........ 3 3. Luật chơi ........ 4",
                "S0003": "Tiêu đề ẩn bị lọt ra ngoài",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    cleaned = clean_pdf_pages(pdf_path, ws_dir)
    render_localized_pages(cleaned, ws_dir, _fonts_dir())

    qa = verify_workspace_layout(ws_dir)
    assert qa["passed"] is False
    assert 1 in qa["flagged_visual_pages"]
    codes = {iss["code"] for iss in qa["pages"][0]["layout_issues"]}
    assert "TEXT_ON_GRAPHIC_COLLISION" in codes
    assert "TOC_STRUCTURE_BROKEN" in codes
    assert "OCCLUDED_TEXT_LEAK" in codes
    assert cli_main(["verify-layout", "--workspace", str(ws_dir)]) == 2


def test_visual_qa_catches_single_word_arrow_overlap_and_table_horizontal_border_graze(
    tmp_path: Path, monkeypatch
) -> None:
    """Negative test for tightened QA checks:
    1) A long line where ONLY the trailing word (~18pt) overlaps a thin arrow painted in background raster
       MUST trigger TEXT_ON_GRAPHIC_COLLISION via the local sliding-window clutter detector.
    2) A multi-line cell whose bottom line cuts into a horizontal table divider MUST trigger BORDER_OR_MARGIN_BREACH.
    """
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Local_Arrow_And_HBorder.pdf"
    doc = fitz.open()
    p = doc.new_page(width=500.0, height=400.0)

    # Raster background with a brown callout arrow at x=248..295, y=82..94 (simulating flattened background art)
    canvas = np.full((400, 500, 3), (238, 232, 218), dtype=np.uint8)
    canvas[83:92, 248:292] = (115, 55, 20)
    buf = io.BytesIO()
    Image.fromarray(canvas).save(buf, format="PNG")
    p.insert_image(p.rect, stream=buf.getvalue())

    p.insert_text((40, 90), "Short original line before arrow", fontsize=11, fontname="helv")
    p.insert_text((360, 210), "1 Solari", fontsize=9, fontname="helv")

    # Horizontal table divider at y=224.0
    div = p.new_shape()
    div.draw_line((340, 224), (440, 224))
    div.finish(color=(0.1, 0.1, 0.1), width=1.2)
    div.commit()

    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    pages = [
        PageInfo(
            page_number=1,
            width_pt=500.0,
            height_pt=400.0,
            page_kind="HYBRID",
            border_segments=[BBoxPt(x=340.0, y=223.4, width=100.0, height=1.2)],
        )
    ]
    blocks = [
        # Original line stops at x=220 (before arrow x=248), but wide box allows VI line to run onto x=248..275!
        TextBlockRecord(
            block_id="P01_B001",
            str_id="S0001",
            page_number=1,
            category="BODY",
            source_text="Short original line before arrow",
            bbox_pt=BBoxPt(x=40.0, y=79.0, width=240.0, height=16.0),
            orig_line_rects=[BBoxPt(x=40.0, y=79.0, width=180.0, height=13.0)],
            font_size_pt=11.0,
        ),
        # 3-line cell overflow cutting right across horizontal border y=224.0
        TextBlockRecord(
            block_id="P01_B002",
            str_id="S0002",
            page_number=1,
            category="TABLE_CELL",
            source_text="1 Solari",
            bbox_pt=BBoxPt(x=355.0, y=200.0, width=32.0, height=22.0),
            orig_line_rects=[BBoxPt(x=355.0, y=200.0, width=32.0, height=11.0)],
            font_size_pt=9.0,
        ),
    ]
    (ws_dir / "01_Page_Analysis.json").write_text(
        json.dumps({"pages": [pi.to_dict() for pi in pages]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (ws_dir / "layout_boxes.json").write_text(
        json.dumps({"blocks": [b.to_dict() for b in blocks]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (ws_dir / "translations_map.json").write_text(
        json.dumps(
            {
                "S0001": "Dòng văn bản tiếng Việt dài chạy tràn một từ cuối đè lên mũi",
                "S0002": "1 Solari 1 Hương liệu",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    cleaned = clean_pdf_pages(pdf_path, ws_dir)
    render_localized_pages(cleaned, ws_dir, _fonts_dir())
    qa = verify_workspace_layout(ws_dir)

    assert qa["passed"] is False
    by_block = {iss["block_id"]: iss["code"] for iss in qa["pages"][0]["layout_issues"] if iss["severity"] == "ERROR"}
    assert by_block.get("P01_B001") == "TEXT_ON_GRAPHIC_COLLISION"
    assert by_block.get("P01_B002") == "BORDER_OR_MARGIN_BREACH"
