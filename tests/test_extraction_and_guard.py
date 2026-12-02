from __future__ import annotations

import json
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz

from vietsub_kit.entity_guard import classify_auto_locked_string
from vietsub_kit.extractor import extract_pdf, merge_batch_tsv
from vietsub_kit.inline_icons import detect_and_extract_inline_icons
from vietsub_kit.mockup_zone import find_protected_mockup_zones, is_inside_mockup_zone
from vietsub_kit.models import BBoxPt, GlossaryDoc, GlossaryTerm, PageInfo, TextBlockRecord
from vietsub_kit.verifier import verify_translations
from vietsub_kit.workspace import create_or_load_workspace


def test_mixed_page_geometry_and_owner_encrypted_pdf_unlock(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Wingspan_Rulebook.pdf"
    doc = fitz.open()

    # Page 1: 400x600 portrait with dark header bar + bright title + rotated side label
    p1 = doc.new_page(width=400, height=600)
    header_shape = p1.new_shape()
    header_shape.draw_rect(fitz.Rect(20, 20, 380, 65))
    header_shape.finish(color=(0.1, 0.12, 0.16), fill=(0.1, 0.12, 0.16))
    header_shape.commit()
    p1.insert_text((130, 48), "WINGSPAN", fontsize=18, fontname="hebo", color=(1.0, 1.0, 1.0))
    p1.insert_text((40, 110), "Each player takes 5 bird cards during setup.", fontsize=10)
    p1.insert_text((385, 300), "SIDEBAR", fontsize=9, rotate=90)

    # Page 2: 800x600 two-page spread
    p2 = doc.new_page(width=800, height=600)
    p2.insert_text((50, 80), "You may not exceed your hand limit unless an ability says otherwise.", fontsize=10)

    # Save encrypted with AES-256 owner password ("secret") and empty user password ("")
    doc.save(
        str(pdf_path),
        encryption=fitz.PDF_ENCRYPT_AES_256,
        owner_pw="secret",
        user_pw="",
        permissions=fitz.PDF_PERM_ACCESSIBILITY,
    )
    doc.close()

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    ws_dir, _ = create_or_load_workspace(pdf_path, out_dir)

    summary = extract_pdf(pdf_path, ws_dir)
    assert summary["total_pages"] == 2
    assert summary["processed_pages"] == 2

    analysis = json.loads((ws_dir / "01_Page_Analysis.json").read_text(encoding="utf-8"))
    pages = [PageInfo.from_dict(p) for p in analysis["pages"]]
    assert len(pages) == 2

    assert pages[0].width_pt == 400.0
    assert pages[0].height_pt == 600.0
    assert pages[0].is_spread is False

    assert pages[1].width_pt == 800.0
    assert pages[1].height_pt == 600.0
    assert pages[1].is_spread is True

    boxes_data = json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))
    blocks = [TextBlockRecord.from_dict(b) for b in boxes_data["blocks"]]

    title_blk = next(b for b in blocks if b.source_text == "WINGSPAN")
    assert title_blk.needs_stroke_halo is True

    rot_blk = next(b for b in blocks if b.source_text == "SIDEBAR")
    assert abs(rot_blk.rotation_deg - 90.0) < 0.5


def test_inline_icon_mid_sentence_extraction(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Inline_Icon_Test.pdf"
    doc = fitz.open()
    page = doc.new_page(width=420, height=300)

    # Draw "Pay 2 " + colored vector coin circle (diameter 12pt) + " to gain 1 card."
    page.insert_text((50, 100), "Pay 2 ", fontsize=11, fontname="helv")
    coin = page.new_shape()
    coin.draw_circle((92, 96), 6)
    coin.finish(color=(0.2, 0.15, 0.0), fill=(0.95, 0.78, 0.12))
    coin.commit()
    page.insert_text((102, 100), " to gain 1 card.", fontsize=11, fontname="helv")

    doc.save(str(pdf_path))
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path)
    summary = extract_pdf(pdf_path, ws_dir)
    assert summary["inline_icons_count"] == 1

    icon_png = ws_dir / "assets" / "icon_p01_01.png"
    assert icon_png.exists()
    assert icon_png.stat().st_size > 80

    boxes_data = json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))
    blocks = [TextBlockRecord.from_dict(b) for b in boxes_data["blocks"]]
    assert len(blocks) == 1
    assert blocks[0].source_text == "Pay 2 [ICON_P01_01] to gain 1 card."
    assert len(blocks[0].inline_icons) == 1
    assert blocks[0].inline_icons[0].token == "[ICON_P01_01]"
    assert blocks[0].inline_icons[0].asset_rel_path == "assets/icon_p01_01.png"


def test_mockup_zone_protects_internal_card_text_while_extracting_callouts(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Card_Anatomy_Test.pdf"
    doc = fitz.open()
    page = doc.new_page(width=500, height=600)

    # Page heading & external callouts
    page.insert_text((40, 45), "CARD ANATOMY", fontsize=16, fontname="hebo")
    page.insert_text((210, 135), "1. Card Title: Unique creature identifier.", fontsize=10)
    page.insert_text((210, 210), "2. Ability Box: Triggered when played.", fontsize=10)

    # Framed card mockup rect: 120 x 170 = 20,400 pt^2 (>= 4000 pt^2 and < 45% of 300,000 pt^2)
    card_shape = page.new_shape()
    card_shape.draw_rect(fitz.Rect(50, 100, 170, 270))
    card_shape.finish(color=(0.2, 0.2, 0.2), fill=(0.96, 0.95, 0.90), width=1.5)
    card_shape.commit()

    # Miniature internal card texts (<= 8.5 pt) inside the card mockup
    page.insert_text((62, 125), "Forest Sprite", fontsize=8.0, fontname="hebo")
    page.insert_text((62, 145), "Habitat: Woodland", fontsize=7.0)
    page.insert_text((62, 215), "Gain 1 berry from supply.", fontsize=7.5)

    doc.save(str(pdf_path))
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path)
    summary = extract_pdf(pdf_path, ws_dir)
    assert summary["protected_mockup_zones_count"] >= 1

    boxes_data = json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))
    extracted_texts = [b["source_text"] for b in boxes_data["blocks"]]

    # Internal card mockup strings MUST NOT be extracted/erased
    assert not any("Forest Sprite" in t for t in extracted_texts)
    assert not any("Habitat: Woodland" in t for t in extracted_texts)
    assert not any("Gain 1 berry" in t for t in extracted_texts)

    # Outside callouts and heading MUST be extracted
    assert any("CARD ANATOMY" in t for t in extracted_texts)
    assert any("1. Card Title: Unique creature identifier." in t for t in extracted_texts)
    assert any("2. Ability Box: Triggered when played." in t for t in extracted_texts)


def test_keep_original_card_lock_and_deterministic_verifier(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    # Unit checks on classify_auto_locked_string
    assert classify_auto_locked_string("2-4", "BODY", None) == (True, "2-4", "NUMBER_OR_SYMBOL")
    assert classify_auto_locked_string("+3", "TABLE_CELL", None) == (True, "+3", "NUMBER_OR_SYMBOL")
    assert classify_auto_locked_string("10%", "TABLE_CELL", None) == (True, "10%", "NUMBER_OR_SYMBOL")
    assert classify_auto_locked_string("(A)", "CALLOUT", None) == (True, "(A)", "NUMBER_OR_SYMBOL")
    assert classify_auto_locked_string("[ICON_P01_01]", "BODY", None) == (True, "[ICON_P01_01]", "ICON_ONLY")
    assert classify_auto_locked_string("White-backed Woodpecker", "CARD_NAME", None) == (
        True,
        "White-backed Woodpecker",
        "PHYSICAL_CARD_LOCK",
    )

    glossary = GlossaryDoc(
        game_title="Wingspan",
        game_slug="wingspan",
        physical_card_lock=True,
        terms=[
            GlossaryTerm(
                source_term="White-backed Woodpecker",
                target_vi="White-backed Woodpecker",
                policy="KEEP_ORIGINAL",
                category="Card",
            ),
            GlossaryTerm(
                source_term="Birdfeeder",
                target_vi="Máng Ăn",
                policy="TRANSLATE_VI",
                category="Component",
            ),
        ],
    )
    assert classify_auto_locked_string("White-backed Woodpecker", "BODY", glossary) == (
        True,
        "White-backed Woodpecker",
        "GLOSSARY_KEEP_ORIGINAL",
    )

    # Build Appendix PDF with heuristic CARD_NAME column, inline icon, bracket token, and conditional rule
    pdf_path = tmp_path / "Wingspan_Appendix.pdf"
    doc = fitz.open()
    page = doc.new_page(width=500, height=500)

    page.insert_text((40, 40), "CARD APPENDIX", fontsize=16, fontname="hebo")
    page.insert_text((40, 90), "2-4", fontsize=10)

    # Narrow left bold column + wider right description column
    page.insert_text((40, 140), "White-backed Woodpecker", fontsize=10, fontname="hebo")
    page.insert_text(
        (190, 140),
        "If you play White-backed Woodpecker, lay 1 [egg] on it.",
        fontsize=10,
    )

    # Sentence with inline icon
    page.insert_text((40, 200), "Pay 2 ", fontsize=10)
    icon_shape = page.new_shape()
    icon_shape.draw_rect(fitz.Rect(74, 190, 86, 202))
    icon_shape.finish(color=(0, 0, 0), fill=(0.2, 0.6, 0.9))
    icon_shape.commit()
    page.insert_text((90, 200), " to draw 3 cards.", fontsize=10)

    doc.save(str(pdf_path))
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path)
    (ws_dir / "03_Terminology_Glossary.json").write_text(
        json.dumps(glossary.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    summary = extract_pdf(pdf_path, ws_dir, glossary=glossary)
    assert summary["auto_locked_count"] >= 2  # "2-4" and "White-backed Woodpecker" locked at 0 tokens

    t_map = json.loads((ws_dir / "translations_map.json").read_text(encoding="utf-8"))
    assert "White-backed Woodpecker" in t_map.values()
    assert "2-4" in t_map.values()

    # Ensure batch_001.tsv does NOT include auto-locked strings
    batch_1 = (ws_dir / "batches" / "batch_001.tsv").read_text(encoding="utf-8")
    assert "\tWhite-backed Woodpecker\n" not in batch_1
    assert "\t2-4\n" not in batch_1

    # Find unlocked str_ids from batch_001.tsv (supports v1.2 3-col and v1.3 4-col section_path header)
    batch_lines = batch_1.splitlines()
    hdr = [c.strip().lower() for c in batch_lines[0].split("\t")]
    src_idx = hdr.index("source_text") if "source_text" in hdr else 2
    str_by_text: dict[str, str] = {}
    for line in batch_lines[1:]:
        parts = line.split("\t")
        sid = parts[0]
        stext = "\t".join(parts[src_idx:])
        str_by_text[stext] = sid

    header_id = str_by_text["CARD APPENDIX"]
    woodpecker_rule_id = next(sid for txt, sid in str_by_text.items() if "If you play White-backed Woodpecker" in txt)
    pay_rule_id = next(sid for txt, sid in str_by_text.items() if "[ICON_P01_01]" in txt)

    # Case A: Bad translation — translates KEEP_ORIGINAL card name, drops [egg], drops [ICON_P01_01], drops number 3
    bad_batch = tmp_path / "batch_001_vi.tsv"
    bad_batch.write_text(
        "\n".join(
            [
                "str_id\ttarget_vi",
                f"{header_id}\tPHỤ LỤC THẺ BÀI",
                f"{woodpecker_rule_id}\tNếu bạn chơi Gõ kiến lưng trắng, đặt một trứng lên thẻ đó.",
                f"{pay_rule_id}\tTrả 2 xu để rút thẻ bài.",
            ]
        ),
        encoding="utf-8",
    )
    merged_cnt = merge_batch_tsv(ws_dir, bad_batch)
    assert merged_cnt == 3

    bad_report = verify_translations(ws_dir)
    assert bad_report["passed"] is False
    error_codes = {e["code"] for e in bad_report["errors"]}
    assert "KEEP_ORIGINAL_VIOLATION" in error_codes
    assert "BRACKET_TOKEN_MISMATCH" in error_codes
    assert "ICON_TOKEN_MISMATCH" in error_codes
    assert "NUMBER_MISMATCH" in error_codes
    assert woodpecker_rule_id in bad_report["critical_rule_ids"]

    # Case B: Valid translation — preserves KEEP_ORIGINAL name, [egg], [ICON_P01_01], and numbers (allowing "một" for 1)
    good_batch = tmp_path / "batch_001_vi.tsv"
    good_batch.write_text(
        "\n".join(
            [
                "str_id\ttarget_vi",
                f"{header_id}\tPHỤ LỤC THẺ BÀI",
                f"{woodpecker_rule_id}\tNếu bạn chơi White-backed Woodpecker, hãy đặt một [egg] lên thẻ đó.",
                f"{pay_rule_id}\tTrả 2 [ICON_P01_01] để rút 3 thẻ bài.",
            ]
        ),
        encoding="utf-8",
    )
    merge_batch_tsv(ws_dir, good_batch)

    good_report = verify_translations(ws_dir, strict_mode=True)
    assert good_report["passed"] is True
    assert good_report["errors"] == []
    assert (ws_dir / "05_Translation_QA_Report.json").exists()


def test_heuristic_card_name_without_glossary_scan_fallback_and_preview(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    # Create a small raster PNG in memory for a SCAN page
    img_doc = fitz.open()
    ip = img_doc.new_page(width=200, height=200)
    sh = ip.new_shape()
    sh.draw_rect(fitz.Rect(0, 0, 200, 200))
    sh.finish(fill=(0.9, 0.9, 0.85))
    sh.commit()
    png_bytes = ip.get_pixmap().tobytes("png")
    img_doc.close()

    pdf_path = tmp_path / "Ark_Appendix.pdf"
    doc = fitz.open()

    # Page 1: Appendix with narrow bold card name column (glossary=None)
    p1 = doc.new_page(width=500, height=600)
    p1.insert_text((40, 45), "CARD REFERENCE APPENDIX", fontsize=15, fontname="hebo")
    p1.insert_text((40, 110), "Silver Lake", fontsize=10, fontname="hebo")
    p1.insert_text((185, 110), "Gain 2 appeal unless your zoo already has 4 water icons.", fontsize=10)

    # Page 2: Pure raster SCAN page (0 vector text blocks)
    p2 = doc.new_page(width=500, height=600)
    p2.insert_image(fitz.Rect(20, 20, 480, 580), stream=png_bytes)

    doc.save(str(pdf_path))
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path)

    # Test preview_pages=1 first
    preview_summary = extract_pdf(pdf_path, ws_dir, preview_pages=1, glossary=None)
    assert preview_summary["total_pages"] == 2
    assert preview_summary["processed_pages"] == 1

    # Verify heuristic CARD_NAME locked "Silver Lake" even without any glossary!
    boxes = json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    silver_blk = next(b for b in boxes if b["source_text"] == "Silver Lake")
    assert silver_blk["category"] == "CARD_NAME"
    assert silver_blk["auto_locked"] is True

    # Now run full extraction across both pages including SCAN page graceful handling
    full_summary = extract_pdf(pdf_path, ws_dir, preview_pages=None, glossary=None)
    assert full_summary["processed_pages"] == 2
    analysis = json.loads((ws_dir / "01_Page_Analysis.json").read_text(encoding="utf-8"))
    assert analysis["pages"][1]["page_kind"] == "SCAN"

    # Verify direct helper contracts & multiline unescaping in merge_batch_tsv
    multiline_vi = tmp_path / "batch_001_vi.tsv"
    raw_batch_lines = (ws_dir / "batches" / "batch_001.tsv").read_text(encoding="utf-8").splitlines()
    batch_header = raw_batch_lines[0].split("\t")
    src_col_idx = batch_header.index("source_text")
    unlocked_lines = raw_batch_lines[1:]
    vi_rows = ["str_id\ttarget_vi"]
    for uline in unlocked_lines:
        cols = uline.split("\t", src_col_idx)
        sid, src = cols[0], cols[src_col_idx]
        if "Silver Lake" in src or "2" in src:
            vi_rows.append(f"{sid}\tNhận 2 điểm thu hút\\nTrừ khi sở thú đã có bốn biểu tượng nước.")
        else:
            vi_rows.append(f"{sid}\tPHỤ LỤC THAM CHIẾU THẺ")
    multiline_vi.write_text("\n".join(vi_rows), encoding="utf-8")

    count = merge_batch_tsv(ws_dir, multiline_vi)
    assert count == len(unlocked_lines)
    merged_map = json.loads((ws_dir / "translations_map.json").read_text(encoding="utf-8"))
    assert any("\n" in val for val in merged_map.values())

    qa = verify_translations(ws_dir)
    assert qa["passed"] is True

    # Direct unit test of is_inside_mockup_zone & detect_and_extract_inline_icons
    zone = BBoxPt(x=50, y=100, width=120, height=170)
    assert is_inside_mockup_zone(BBoxPt(x=70, y=130, width=40, height=10), [zone]) is True
    assert is_inside_mockup_zone(BBoxPt(x=220, y=130, width=80, height=12), [zone]) is False

    icon_doc = fitz.open()
    ipage = icon_doc.new_page(width=300, height=120)
    sh2 = ipage.new_shape()
    sh2.draw_circle((90, 54), 5)
    sh2.finish(color=(0, 0, 0), fill=(1, 0, 0))
    sh2.commit()
    spans = [
        {"bbox": (40.0, 48.0, 80.0, 60.0), "text": "Cost: "},
        {"bbox": (100.0, 48.0, 160.0, 60.0), "text": " action."},
    ]
    reconstructed, refs = detect_and_extract_inline_icons(
        page=ipage,
        line_bbox=BBoxPt(x=40.0, y=48.0, width=120.0, height=12.0),
        spans=spans,
        assets_dir=tmp_path / "direct_assets",
        page_num=3,
        icon_counter_start=2,
    )
    icon_doc.close()
    assert reconstructed == "Cost: [ICON_P03_02] action."
    assert len(refs) == 1
    assert refs[0].token == "[ICON_P03_02]"
    assert (tmp_path / "direct_assets" / "icon_p03_02.png").exists()
    assert find_protected_mockup_zones is not None


def test_dot_leader_index_and_stacked_credit_rows_stay_separate(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Index_And_Credits.pdf"
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)

    # Left column: 3 tightly stacked dot-leader index rows
    page.insert_text((36, 70), "Add Zombies . . . . . . . . . . . . . . . . . . 12, 13", fontsize=10)
    page.insert_text((36, 84), "Attack . . . . . . . . . . . . . . . . . . . . . . . 8, 9", fontsize=10)
    page.insert_text((36, 98), "Setup . . . . . . . . . . . . . . . . . . . . . . . . 6, 7", fontsize=10)

    # Right column: 3 stacked centered "Role: Name" credit rows
    page.insert_text((370, 70), "Producer: Colby Dauch", fontsize=10)
    page.insert_text((360, 84), "Illustrator: Fernanda Suarez", fontsize=10)
    page.insert_text((382, 98), "Writer: Mr. Bistro", fontsize=10)

    doc.save(str(pdf_path))
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path)
    extract_pdf(pdf_path, ws_dir)
    blocks = json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    texts = [b["source_text"] for b in blocks]

    assert any(t.startswith("Add Zombies") and t.endswith("12, 13") for t in texts)
    assert any(t.startswith("Attack") and t.endswith("8, 9") for t in texts)
    assert any(t.startswith("Setup") and t.endswith("6, 7") for t in texts)
    assert "Producer: Colby Dauch" in texts
    assert "Illustrator: Fernanda Suarez" in texts
    assert "Writer: Mr. Bistro" in texts
    assert all("\n" not in t for t in texts)


def test_floating_card_text_wrap_auto_splits_and_trims_mockup_zone(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Card_Wrap_Test.pdf"
    doc = fitz.open()
    page = doc.new_page(width=500, height=600)

    # Floating card mockup on the right (x=215..345, y=100..235) with mixed 9.8pt short label + <=7.5pt miniature lines
    card = page.new_shape()
    card.draw_rect(fitz.Rect(215, 100, 345, 235))
    card.finish(color=(0.15, 0.15, 0.15), fill=(0.94, 0.94, 0.96), width=1.2)
    card.commit()
    page.insert_text((252, 120), "BLIZZARD", fontsize=9.8, fontname="hebo")
    page.insert_text((226, 145), "Prevent: 1 fuel per player", fontsize=7.0)
    page.insert_text((226, 165), "Fail: Lose 2 morale now.", fontsize=7.0)
    page.insert_text((226, 185), "Extra: Draw 1 crisis card.", fontsize=6.8)

    # Paragraph wrapping beside the floating card (3 narrow lines x=40..195) then widening underneath (x=40..345)
    page.insert_text((40, 120), "During the crisis phase each", fontsize=10)
    page.insert_text((40, 134), "player may secretly contribute", fontsize=10)
    page.insert_text((40, 148), "cards from their hand to help", fontsize=10)
    page.insert_text((40, 162), "resolve the active threat before zombies overwhelm the colony gate.", fontsize=10)
    page.insert_text((40, 176), "Any unmatched symbols count against the group total immediately.", fontsize=10)

    doc.save(str(pdf_path))
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path)
    summary = extract_pdf(pdf_path, ws_dir)
    assert summary["protected_mockup_zones_count"] >= 1

    blocks = json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    texts = [b["source_text"] for b in blocks]

    # Card mockup internal strings MUST stay protected
    assert not any("BLIZZARD" in t for t in texts)
    assert not any("Prevent: 1 fuel" in t for t in texts)

    # Wrapped paragraph MUST split into 2 distinct blocks (narrow upper beside card + wide lower below)
    top_blocks = [b for b in blocks if "During the crisis phase" in b["source_text"]]
    bot_blocks = [b for b in blocks if "resolve the active threat" in b["source_text"]]
    assert len(top_blocks) == 1
    assert len(bot_blocks) == 1
    assert top_blocks[0]["block_id"] != bot_blocks[0]["block_id"]
    assert top_blocks[0]["bbox_pt"]["width"] < 185.0
    assert bot_blocks[0]["bbox_pt"]["width"] > 240.0


def test_mixed_leadin_definition_merges_at_body_style(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Leadin_Def_Test.pdf"
    doc = fitz.open()
    page = doc.new_page(width=500, height=400)

    # Line 1: Bold colored 11pt lead-in + 9.5pt regular body continuation
    page.insert_text((40, 100), "First Player Token:", fontsize=11.0, fontname="hebo", color=(0.7, 0.1, 0.1))
    page.insert_text((142, 100), " This token identifies the", fontsize=9.5, fontname="helv", color=(0.1, 0.1, 0.1))
    # Line 2: 9.5pt regular body continuation
    page.insert_text((40, 113), "active player at the start of every colony round.", fontsize=9.5, fontname="helv", color=(0.1, 0.1, 0.1))

    doc.save(str(pdf_path))
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path)
    extract_pdf(pdf_path, ws_dir)
    blocks = json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]

    merged = [b for b in blocks if "First Player Token:" in b["source_text"]]
    assert len(merged) == 1
    assert "active player at the start of every colony round." in merged[0]["source_text"]
    assert abs(merged[0]["font_size_pt"] - 9.5) <= 0.2

