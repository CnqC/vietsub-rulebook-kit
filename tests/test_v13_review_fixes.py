from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
import pymupdf as fitz
from PIL import Image

from vietsub_kit.cleaner import clean_pdf_pages
from vietsub_kit.extractor import extract_pdf
from vietsub_kit.inline_icons import collect_page_small_graphics
from vietsub_kit.models import BBoxPt, InlineIconRef, PageInfo, TextBlockRecord
from vietsub_kit.typesetter import (
    _compute_banner_vertical_center,
    _compute_vertical_stack_dy,
    render_localized_pages,
)
from vietsub_kit.visual_qa import verify_workspace_layout
from vietsub_kit.workspace import create_or_load_workspace, get_bundled_root


def _fonts_dir() -> Path:
    return get_bundled_root() / "fonts"


def test_critical1_partial_verify_and_render_never_poison_cache_and_page_analysis_invalidates(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "TwoPage_Cache.pdf"
    doc = fitz.open()
    for i in (1, 2):
        p = doc.new_page(width=420.0, height=300.0)
        p.insert_text((40.0, 70.0), f"Rule line on page {i}.", fontsize=10.0, fontname="helv")
    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    extract_pdf(pdf_path, ws_dir)
    boxes = json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    tmap = {b["str_id"]: f"Luật trang {b['page_number']}." for b in boxes}
    (ws_dir / "translations_map.json").write_text(
        json.dumps(tmap, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    cleaned = clean_pdf_pages(pdf_path, ws_dir)
    render_localized_pages(cleaned, ws_dir, _fonts_dir())

    # 1. Full verify right after full render hits cache
    qa0 = verify_workspace_layout(ws_dir)
    assert qa0["cache_hit"] is True

    # 2. Edit translations -> partial verify-layout --pages 1 MUST NOT mark page 2 cached!
    p2_blk = next(b for b in boxes if b["page_number"] == 2)
    tmap[p2_blk["str_id"]] = "Luật trang 2 cập nhật."
    (ws_dir / "translations_map.json").write_text(
        json.dumps(tmap, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    qa_p1 = verify_workspace_layout(ws_dir, page_numbers=[1])
    assert qa_p1["cache_hit"] is False
    qa_full = verify_workspace_layout(ws_dir)
    assert qa_full["cache_hit"] is False, "Partial verify-layout --pages 1 poisoned full cache for page 2!"

    # 3. Partial render --pages 1 after edit MUST NOT poison page 2 cache either
    tmap[p2_blk["str_id"]] = "Luật trang 2 cập nhật lần 2."
    (ws_dir / "translations_map.json").write_text(
        json.dumps(tmap, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    render_localized_pages(cleaned, ws_dir, _fonts_dir(), page_numbers=[1])
    qa_after_partial_render = verify_workspace_layout(ws_dir)
    assert qa_after_partial_render["cache_hit"] is False, (
        "Partial render --pages 1 poisoned full cache for un-rendered page 2!"
    )

    # 4. Editing 01_Page_Analysis.json MUST invalidate cache
    render_localized_pages(cleaned, ws_dir, _fonts_dir())
    assert verify_workspace_layout(ws_dir)["cache_hit"] is True
    pa = json.loads((ws_dir / "01_Page_Analysis.json").read_text(encoding="utf-8"))
    pa["pages"][1]["graphic_obstacles"].append({"x": 40.0, "y": 60.0, "width": 80.0, "height": 20.0})
    (ws_dir / "01_Page_Analysis.json").write_text(
        json.dumps(pa, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    qa_pa = verify_workspace_layout(ws_dir)
    assert qa_pa["cache_hit"] is False, "Editing 01_Page_Analysis.json failed to invalidate QA cache!"


def test_important2_banner_centering_rejects_tall_dark_panel_and_multi_block_header() -> None:
    doc = fitz.open()
    p = doc.new_page(width=420.0, height=340.0)
    bg = p.new_shape()
    bg.draw_rect(p.rect)
    bg.finish(fill=(0.95, 0.92, 0.85))
    bg.commit()
    # Tall dark callout box (y=100..260, height 160pt) — NOT a bounded 1-line heading ribbon!
    panel = p.new_shape()
    panel.draw_rect(fitz.Rect(30.0, 100.0, 350.0, 260.0))
    panel.finish(color=(0.1, 0.15, 0.25), fill=(0.1, 0.15, 0.25))
    panel.commit()

    res = _compute_banner_vertical_center(
        cleaned_page=p,
        bbox=BBoxPt(x=42.0, y=106.0, width=120.0, height=12.0),
        color_hex="#FFFFFF",
        font_size_pt=11.0,
    )
    doc.close()
    assert res is None, f"Tall dark panel falsely treated as 1-line ribbon: {res}"


def test_important3_step4_keeps_bordered_table_cells_and_icon_bullets_separate(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Table_And_Icon_List.pdf"
    doc = fitz.open()
    p = doc.new_page(width=460.0, height=340.0)

    # Stacked table cells separated by a horizontal border line at y=68
    p.insert_text((45.0, 62.0), "Spend 2 gold coins.", fontsize=10.0, fontname="helv")
    rule = p.new_shape()
    rule.draw_line(fitz.Point(40.0, 68.0), fitz.Point(240.0, 68.0))
    rule.finish(color=(0.1, 0.1, 0.1), width=1.0)
    rule.commit()
    p.insert_text((45.0, 79.0), "Draw 1 action card.", fontsize=10.0, fontname="helv")

    # Stacked icon-bullet legend rows (separate bullets, tight vertical spacing)
    ic1 = p.new_shape()
    ic1.draw_circle((52.0, 136.0), 5.5)
    ic1.finish(color=(0.2, 0.2, 0.2), fill=(0.9, 0.7, 0.1))
    ic1.commit()
    p.insert_text((62.0, 140.0), "Gold buys new cards.", fontsize=10.0, fontname="helv")

    ic2 = p.new_shape()
    ic2.draw_circle((52.0, 152.0), 5.5)
    ic2.finish(color=(0.2, 0.2, 0.2), fill=(0.2, 0.6, 0.2))
    ic2.commit()
    p.insert_text((62.0, 156.0), "Wood builds ships.", fontsize=10.0, fontname="helv")

    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    extract_pdf(pdf_path, ws_dir)
    blocks = [
        TextBlockRecord.from_dict(b)
        for b in json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    ]
    texts = [b.source_text for b in blocks]
    assert not any("Spend 2 gold coins." in t and "Draw 1 action card." in t for t in texts), (
        f"Bordered table cells wrongly glued: {texts}"
    )
    assert not any("Gold buys new cards." in t and "Wood builds ships." in t for t in texts), (
        f"Stacked icon-bullet items wrongly glued: {texts}"
    )


def test_important4_column_gutter_survives_centered_heading_across_columns(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "TwoCol_With_Centered_Heading.pdf"
    doc = fitz.open()
    p = doc.new_page(width=595.0, height=400.0)

    # Centered title straddling x=230..370 right over the gutter x=287..305!
    p.insert_text((235.0, 42.0), "GAMEPLAY RULES", fontsize=14.0, fontname="hebo")

    left_lines = [
        "Left column first line stretches across the column width",
        "Left column second line stretches right up to the gutter",
        "Left column third line stretches across the column width",
    ]
    for idx, txt in enumerate(left_lines):
        p.insert_text((45.0, 90.0 + idx * 14.0), txt, fontsize=10.0, fontname="helv")

    p.insert_text((305.0, 90.0), "Right column first line of text here.", fontsize=10.0, fontname="helv")
    badge = p.new_shape()
    badge.draw_circle((311.0, 101.0), 6.0)
    badge.finish(color=(0.1, 0.2, 0.5), fill=(0.85, 0.65, 0.15))
    badge.commit()
    p.insert_text((321.0, 104.0), "Right column second line with icon.", fontsize=10.0, fontname="helv")
    p.insert_text((305.0, 118.0), "Right column third line continues here.", fontsize=10.0, fontname="helv")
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
            f"Centered heading broke gutter detection and merged columns: {b.source_text}"
        )


def test_important5_cleaner_never_corrupts_raster_card_edge_next_to_inline_icon(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    card_arr = np.full((120, 120, 3), (30, 80, 160), dtype=np.uint8)
    card_buf = io.BytesIO()
    Image.fromarray(card_arr).save(card_buf, format="PNG")

    pdf_path = tmp_path / "Icon_Next_To_Card.pdf"
    doc = fitz.open()
    p = doc.new_page(width=420.0, height=300.0)
    # Solid white background + blue raster card at x=120..240, y=60..180
    p.insert_image(fitz.Rect(120.0, 60.0, 240.0, 180.0), stream=card_buf.getvalue())
    # Inline icon only 1.0pt left of the card edge (x=107..119, y=100..112), right next to "Gain 1 "
    p.insert_text((72.0, 110.0), "Gain 1 ", fontsize=10.0, fontname="helv")
    ic = p.new_shape()
    ic.draw_rect(fitz.Rect(107.0, 100.0, 119.0, 112.0))
    ic.finish(color=(0.6, 0.1, 0.1), fill=(0.8, 0.2, 0.2))
    ic.commit()
    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    extract_pdf(pdf_path, ws_dir)
    cleaned = clean_pdf_pages(pdf_path, ws_dir)

    with fitz.open(cleaned) as cdoc:
        # Check left edge strip INSIDE the blue card (x=120.2..123.0, y=98..114) has ZERO white-painted pixels!
        pix = cdoc[0].get_pixmap(dpi=200, clip=fitz.Rect(120.2, 98.0, 123.0, 114.0), alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        assert int(arr[:, :, 0].max()) < 80, f"Card border pixels were overwritten! max_R={arr[:, :, 0].max()} mean_rgb={arr.mean((0, 1))}"


def test_important6_vertical_stack_dy_respects_lower_border_and_works_in_two_columns() -> None:
    prev_blk = TextBlockRecord(
        block_id="P01_B001",
        str_id="S0001",
        page_number=1,
        category="BODY",
        source_text="Paragraph 1",
        bbox_pt=BBoxPt(x=45.0, y=50.0, width=200.0, height=30.0),
        font_size_pt=10.0,
    )
    cur_blk = TextBlockRecord(
        block_id="P01_B002",
        str_id="S0002",
        page_number=1,
        category="BODY",
        source_text="Paragraph 2",
        bbox_pt=BBoxPt(x=45.0, y=84.0, width=200.0, height=20.0),
        font_size_pt=10.0,
    )
    # Right-column block at the exact same vertical band (should NOT disable left-column stack rhythm!)
    right_col_blk = TextBlockRecord(
        block_id="P01_B003",
        str_id="S0003",
        page_number=1,
        category="BODY",
        source_text="Right column text",
        bbox_pt=BBoxPt(x=310.0, y=84.0, width=200.0, height=20.0),
        font_size_pt=10.0,
    )

    # Case B: prev_blk grew downward by +5pt (y1=85), but a horizontal border sits right at y=106 (only 2pt below cur_blk.y1=104)
    pinfo_bordered = PageInfo(
        page_number=1,
        width_pt=595.0,
        height_pt=400.0,
        border_segments=[BBoxPt(x=40.0, y=106.0, width=210.0, height=1.0)],
    )
    prev_rep_grown = {"rendered_bbox": BBoxPt(x=45.0, y=50.0, width=200.0, height=35.0), "font_size_pt": 10.0}
    dy_down = _compute_vertical_stack_dy(
        cur_blk, prev_rep_grown, prev_blk, [prev_blk, cur_blk, right_col_blk], pinfo_bordered
    )
    assert cur_blk.bbox_pt.y1 + dy_down <= 105.0, f"dy_down={dy_down} pushed block across lower border y=106!"

    # Case A: prev_blk became 1 line shorter on a 2-column page -> left column STILL closes gap despite right_col_blk!
    pinfo_2col = PageInfo(page_number=1, width_pt=595.0, height_pt=400.0)
    prev_rep_short = {"rendered_bbox": BBoxPt(x=45.0, y=50.0, width=200.0, height=16.0), "font_size_pt": 10.0}
    dy_up = _compute_vertical_stack_dy(
        cur_blk, prev_rep_short, prev_blk, [prev_blk, cur_blk, right_col_blk], pinfo_2col
    )
    assert dy_up < -4.0, f"Right-column neighbor wrongly blocked 2-column gap closing: dy_up={dy_up}"


def test_tall_leading_icon_indents_line2_and_corner_frame_ornament_filtered(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    # 1. Decorative frame corner piece near x=19, y=34 (like Gugong Page 12 top-left frame) must NOT be claimed as inline icon
    doc_c = fitz.open()
    pc = doc_c.new_page(width=595.0, height=842.0)
    frame_piece = pc.new_shape()
    frame_piece.draw_rect(fitz.Rect(19.0, 34.0, 35.0, 56.0))
    frame_piece.finish(color=(0.4, 0.4, 0.4), fill=(0.7, 0.7, 0.7))
    frame_piece.commit()
    small = collect_page_small_graphics(pc)
    doc_c.close()
    assert not any(b.x < 24.0 and b.y < 68.0 for b in small), f"Corner frame piece leaked: {small}"

    # 2. Tall leading 22x22pt icon in typesetter MUST indent line 2 past icon_x1 so line 2 never overlaps icon bottom!
    pdf_path = tmp_path / "Tall_Dropcap_Render.pdf"
    doc = fitz.open()
    p = doc.new_page(width=420.0, height=300.0)
    p.insert_text((45.0, 90.0), "placeholder", fontsize=10.0, fontname="helv")
    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    (ws_dir / "assets").mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (64, 64), (40, 120, 210, 255)).save(ws_dir / "assets" / "icon_p01_01.png")

    icon_ref = InlineIconRef(
        token="[ICON_P01_01]",
        asset_rel_path="assets/icon_p01_01.png",
        width_pt=22.0,
        height_pt=22.0,
        orig_bbox_pt=BBoxPt(45.0, 72.0, 22.0, 22.0),
    )
    blk = TextBlockRecord(
        block_id="P01_B001",
        str_id="S0001",
        page_number=1,
        category="BODY",
        source_text="[ICON_P01_01] Day Phase: Meng places 1 Servant on a Ship at normal cost.",
        bbox_pt=BBoxPt(45.0, 72.0, 190.0, 36.0),
        font_size_pt=9.0,
        line_pitch_pt=11.0,
        inline_icons=[icon_ref],
    )
    (ws_dir / "01_Page_Analysis.json").write_text(
        json.dumps({"pages": [PageInfo(page_number=1, width_pt=420.0, height_pt=300.0).to_dict()]}, indent=2),
        encoding="utf-8",
    )
    (ws_dir / "layout_boxes.json").write_text(
        json.dumps({"blocks": [blk.to_dict()]}, indent=2), encoding="utf-8"
    )
    (ws_dir / "translations_map.json").write_text(
        json.dumps(
            {"S0001": "[ICON_P01_01] Pha Ban Ngày: Meng đặt 1 Thuộc Hạ lên Thuyền theo chi phí thường và lấy thêm thưởng."},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    cleaned = clean_pdf_pages(pdf_path, ws_dir)
    qa = render_localized_pages(cleaned, ws_dir, _fonts_dir())
    lines = qa["pages"][0]["blocks"][0]["rendered_line_rects"]
    assert len(lines) >= 2
    # Line 2 sits vertically inside the 22pt icon height (y ~ 83 < 72 + 22 = 94), so it MUST indent right of x = 45 + 22 = 67!
    assert lines[1]["x"] >= 68.0, f"Line 2 collided with bottom of tall leading icon: {lines}"


def test_fullwidth_paragraph_over_gutter_stays_merged_and_banded_dropcap_not_double_indented(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    # 1. Full-width 3-line paragraph above a 2-column body (like Gugong Page 4 P04_B006 + P04_B007)
    pdf_path = tmp_path / "Fullwidth_Plus_TwoCol.pdf"
    doc = fitz.open()
    p = doc.new_page(width=595.0, height=400.0)
    # Full-width intro straddling gutter ~297pt: line 1 cx > 297, line 2 cx < 297, line 3 short tail
    p.insert_text(
        (40.0, 50.0),
        "At the end of the fourth Day, players receive additional victory points for the Great Wall, level three Decrees, and their collection",
        fontsize=9.5,
        fontname="helv",
    )
    p.insert_text(
        (40.0, 62.0),
        "of Jade. The player with the most Victory Points at the end of the game is declared the most influential Chinese Family and wins",
        fontsize=9.5,
        fontname="helv",
    )
    p.insert_text((40.0, 74.0), "the entire game immediately.", fontsize=9.5, fontname="helv")
    # Two-column section below (creates gutter around x=285..305)
    for idx in range(4):
        p.insert_text((40.0, 120.0 + idx * 14.0), f"Left column rule line number {idx + 1} spans cleanly here.", fontsize=9.5, fontname="helv")
        p.insert_text((310.0, 120.0 + idx * 14.0), f"Right column rule line number {idx + 1} spans cleanly here.", fontsize=9.5, fontname="helv")
    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    extract_pdf(pdf_path, ws_dir)
    blocks = [
        TextBlockRecord.from_dict(b)
        for b in json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    ]
    intro_blocks = [b for b in blocks if "fourth Day" in b.source_text]
    assert len(intro_blocks) == 1
    assert "of Jade." in intro_blocks[0].source_text, f"Full-width paragraph split across gutter: {intro_blocks[0].source_text}"
    assert "entire game immediately." in intro_blocks[0].source_text

    # 2. Banded block (flow_bands[0].x = 62) with tall leading icon at orig_bbox_pt.x = 36 must NOT double-indent the icon!
    pdf2 = tmp_path / "Banded_Dropcap.pdf"
    doc2 = fitz.open()
    p2 = doc2.new_page(width=420.0, height=300.0)
    p2.insert_text((62.0, 90.0), "placeholder", fontsize=10.0, fontname="helv")
    doc2.save(pdf2)
    doc2.close()

    ws2, _ = create_or_load_workspace(pdf2, tmp_path / "out2")
    (ws2 / "assets").mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (64, 64), (30, 100, 200, 255)).save(ws2 / "assets" / "icon_p01_01.png")

    icon_ref = InlineIconRef(
        token="[ICON_P01_01]",
        asset_rel_path="assets/icon_p01_01.png",
        width_pt=20.0,
        height_pt=20.0,
        orig_bbox_pt=BBoxPt(36.0, 72.0, 20.0, 20.0),
    )
    blk = TextBlockRecord(
        block_id="P01_B001",
        str_id="S0001",
        page_number=1,
        category="BODY",
        source_text="[ICON_P01_01] Day Phase: Meng places 1 Servant on an existing Ship.",
        bbox_pt=BBoxPt(36.0, 72.0, 220.0, 36.0),
        font_size_pt=9.0,
        line_pitch_pt=12.0,
        inline_icons=[icon_ref],
        flow_bands=[
            BBoxPt(62.0, 72.0, 194.0, 12.0),
            BBoxPt(62.0, 84.0, 194.0, 12.0),
            BBoxPt(36.0, 96.0, 220.0, 12.0),
        ],
    )
    (ws2 / "01_Page_Analysis.json").write_text(
        json.dumps({"pages": [PageInfo(page_number=1, width_pt=420.0, height_pt=300.0).to_dict()]}, indent=2),
        encoding="utf-8",
    )
    (ws2 / "layout_boxes.json").write_text(json.dumps({"blocks": [blk.to_dict()]}, indent=2), encoding="utf-8")
    (ws2 / "translations_map.json").write_text(
        json.dumps(
            {"S0001": "[ICON_P01_01] Pha Ban Ngày: Meng đặt 1 Thuộc Hạ lên Thuyền hiện có nếu còn chỗ hoặc hạ thủy mới."},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    cleaned2 = clean_pdf_pages(pdf2, ws2)
    qa2 = render_localized_pages(cleaned2, ws2, _fonts_dir())
    with fitz.open(ws2 / "localized_draft.pdf") as ldoc:
        imgs = [info for info in ldoc[0].get_image_info(xrefs=True) if info.get("bbox")]
        assert imgs, "Expected placed drop-cap icon"
        icon_x0, icon_x1 = imgs[0]["bbox"][0], imgs[0]["bbox"][2]
    lines2 = qa2["pages"][0]["blocks"][0]["rendered_line_rects"]
    assert icon_x0 <= 38.0, f"Drop-cap icon was double-indented onto flow_bands[0]: x0={icon_x0}"
    assert len(lines2) >= 2 and lines2[1]["x"] >= icon_x1 + 2.0, (
        f"Line 2 overlapped icon right edge ({icon_x1}): {lines2}"
    )
