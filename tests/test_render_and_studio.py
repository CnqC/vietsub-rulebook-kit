from __future__ import annotations

import io
import json
import threading
import urllib.request
from pathlib import Path

import numpy as np
import pymupdf as fitz
from PIL import Image

from vietsub_kit.cleaner import clean_pdf_pages
from vietsub_kit.cli import main as cli_main
from vietsub_kit.exporter import export_final_pdf
from vietsub_kit.models import BBoxPt, InlineIconRef, PageInfo, TextBlockRecord
from vietsub_kit.studio import (
    apply_quick_replace,
    create_studio_server,
    generate_static_review_html,
)
from vietsub_kit.typesetter import render_localized_pages
from vietsub_kit.workspace import create_or_load_workspace, get_bundled_root


def _fonts_dir() -> Path:
    return get_bundled_root() / "fonts"


def _write_ws_files(
    ws_dir: Path,
    pages: list[PageInfo],
    blocks: list[TextBlockRecord],
    translations: dict[str, str],
) -> None:
    (ws_dir / "01_Page_Analysis.json").write_text(
        json.dumps({"pages": [p.to_dict() for p in pages]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (ws_dir / "layout_boxes.json").write_text(
        json.dumps({"blocks": [b.to_dict() for b in blocks]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (ws_dir / "translations_map.json").write_text(
        json.dumps(translations, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def test_stacked_vietnamese_diacritics_and_surgical_cleaning(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    src_pdf = tmp_path / "Sample_Rulebook.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595.0, height=842.0)
    # Decorative vector frame & shaded header box that must survive cleaning
    page.draw_rect(fitz.Rect(30, 30, 565, 812), color=(0.55, 0.35, 0.15), fill=(0.98, 0.96, 0.92), width=2.0)
    page.draw_rect(fitz.Rect(45, 50, 550, 95), color=(0.2, 0.2, 0.2), fill=(0.18, 0.22, 0.30), width=1.0)
    page.insert_text((55, 78), "PLAYER TURN UPDATE", fontsize=16, color=(1, 1, 1))
    page.insert_text((55, 130), "Place 2 Clan members and gain special bonus.", fontsize=11, color=(0.1, 0.1, 0.1))

    # Protected card mockup zone whose English card title must never be touched
    mockup_rect = fitz.Rect(60, 400, 240, 620)
    page.draw_rect(mockup_rect, color=(0.1, 0.3, 0.2), fill=(0.9, 0.95, 0.9), width=1.5)
    page.insert_text((80, 435), "Silver Lake", fontsize=13, color=(0.05, 0.2, 0.1))
    doc.save(src_pdf)
    doc.close()

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    ws_dir, _ = create_or_load_workspace(src_pdf, out_dir)

    pages = [
        PageInfo(
            page_number=1,
            width_pt=595.0,
            height_pt=842.0,
            page_kind="VECTOR",
            protected_mockup_zones=[BBoxPt(x=60, y=400, width=180, height=220)],
        )
    ]
    target_sentence = "CẬP NHẬT LƯỢT NGƯỜI CHƠI: Đặt 2 thành viên Gia tộc & nhận thưởng đặc biệt ữ ể ậ ệ Đ"
    blocks = [
        TextBlockRecord(
            block_id="P01-001",
            str_id="S0001",
            page_number=1,
            category="heading",
            source_text="PLAYER TURN UPDATE",
            bbox_pt=BBoxPt(x=50, y=54, width=490, height=36),
            font_size_pt=14.0,
            color_hex="#FFFFFF",
            is_bold=True,
            needs_stroke_halo=True,
            stroke_color_hex="#000000",
        ),
        TextBlockRecord(
            block_id="P01-002",
            str_id="S0002",
            page_number=1,
            category="body",
            source_text="Place 2 Clan members and gain special bonus.",
            bbox_pt=BBoxPt(x=50, y=114, width=490, height=60),
            font_size_pt=11.0,
            color_hex="#1A1A1A",
        ),
    ]
    _write_ws_files(
        ws_dir,
        pages=pages,
        blocks=blocks,
        translations={
            "S0001": "GIAI ĐOẠN HÀNH ĐỘNG CHÍNH",
            "S0002": target_sentence,
        },
    )

    cleaned_pdf = clean_pdf_pages(src_pdf, ws_dir)
    with fitz.open(cleaned_pdf) as cdoc:
        cleaned_txt = cdoc[0].get_text("text")
        assert "Place 2 Clan members" not in cleaned_txt
        assert "PLAYER TURN UPDATE" not in cleaned_txt
        # Protected mockup card text & vector frames remain 100% intact
        assert "Silver Lake" in cleaned_txt
        assert len(cdoc[0].get_drawings()) >= 3

    qa_res = render_localized_pages(cleaned_pdf, ws_dir, _fonts_dir())
    assert qa_res["auto_pass_pages"] == [1]
    assert qa_res["flagged_pages"] == []

    final_target = out_dir / "ClanGame_VietSub_Rulebook.pdf"
    exp_res = export_final_pdf(ws_dir, final_target)
    assert exp_res["used_sandbox_fallback"] is False
    assert Path(exp_res["output_path"]).exists()

    with fitz.open(exp_res["output_path"]) as fdoc:
        extracted = " ".join(fdoc[0].get_text("text").split())
        assert target_sentence in extracted
        assert "GIAI ĐOẠN HÀNH ĐỘNG CHÍNH" in extracted
        assert "Silver Lake" in extracted
        assert "?" not in extracted
        assert "\ufffd" not in extracted
        # Verify stroke halo did NOT duplicate selectable text
        assert extracted.count("GIAI ĐOẠN HÀNH ĐỘNG CHÍNH") == 1


def test_dynamic_inline_icon_horizontal_flow_no_glyph_overlap(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    src_pdf = tmp_path / "Icon_Rulebook.pdf"
    doc = fitz.open()
    page = doc.new_page(width=500.0, height=300.0)
    page.draw_rect(fitz.Rect(20, 20, 480, 280), fill=(0.96, 0.95, 0.90), color=(0.4, 0.4, 0.4))
    page.insert_text((45, 92), "Gain 2     coins from the supply.", fontsize=11, color=(0.1, 0.1, 0.1))
    # Draw old inline icon at English position x=85..97
    old_icon_buf = io.BytesIO()
    Image.new("RGB", (24, 24), (210, 160, 20)).save(old_icon_buf, format="PNG")
    page.insert_image(fitz.Rect(85, 81, 97, 93), stream=old_icon_buf.getvalue())
    doc.save(src_pdf)
    doc.close()

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    ws_dir, _ = create_or_load_workspace(src_pdf, out_dir)

    # Save extracted inline icon PNG into workspace assets
    icon_rel = "assets/icon_p01_01.png"
    icon_file = ws_dir / icon_rel
    icon_file.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (32, 32), (230, 175, 25, 255)).save(icon_file, format="PNG")

    pages = [PageInfo(page_number=1, width_pt=500.0, height_pt=300.0, page_kind="VECTOR")]
    blocks = [
        TextBlockRecord(
            block_id="P01-001",
            str_id="S0001",
            page_number=1,
            category="body",
            source_text="Gain 2 [ICON_P01_01] coins from the supply.",
            bbox_pt=BBoxPt(x=40, y=78, width=380, height=44),
            font_size_pt=11.0,
            inline_icons=[
                InlineIconRef(
                    token="[ICON_P01_01]",
                    asset_rel_path=icon_rel,
                    width_pt=12.0,
                    height_pt=12.0,
                    orig_bbox_pt=BBoxPt(x=85, y=81, width=12, height=12),
                )
            ],
        )
    ]
    _write_ws_files(
        ws_dir,
        pages=pages,
        blocks=blocks,
        translations={
            "S0001": "Khi thực hiện hành động này, nhận ngay 2 [ICON_P01_01] xu vàng từ kho chung.",
        },
    )

    cleaned_pdf = clean_pdf_pages(src_pdf, ws_dir)
    render_localized_pages(cleaned_pdf, ws_dir, _fonts_dir())

    draft_pdf = ws_dir / "localized_draft.pdf"
    with fitz.open(draft_pdf) as rdoc:
        rpage = rdoc[0]
        full_txt = rpage.get_text("text")
        assert "[ICON_P01_01]" not in full_txt
        assert "nhận ngay 2" in full_txt
        assert "xu vàng từ kho chung." in full_txt

        words = rpage.get_text("words")
        images = rpage.get_image_info()
        assert len(images) >= 1
        # The last placed image is the reflowed inline icon
        icon_bbox = fitz.Rect(images[-1]["bbox"])
        assert icon_bbox.width > 8.0 and icon_bbox.height > 8.0
        # Icon must have shifted horizontally past "Khi thực hiện hành động này, nhận ngay 2" (well right of old x=85)
        assert icon_bbox.x0 > 150.0

        # Assert ZERO horizontal/vertical glyph overlap between any rendered word and the inline icon
        for wx0, wy0, wx1, wy1, wtxt, *_ in words:
            word_rect = fitz.Rect(wx0, wy0, wx1, wy1)
            overlap = word_rect & icon_bbox
            assert overlap.is_empty, f"Word '{wtxt}' ({word_rect}) overlapped inline icon ({icon_bbox})!"


def test_sandbox_safe_save_shield_fallback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    ws_dir = tmp_path / "ws"
    ws_dir.mkdir(parents=True)

    # Create a localized_draft.pdf with an oversized uncompressed raster XObject to exercise optimizer + exporter
    doc = fitz.open()
    p = doc.new_page(width=400, height=400)
    arr = np.full((600, 600, 3), 220, dtype=np.uint8)
    png_buf = io.BytesIO()
    Image.fromarray(arr).save(png_buf, format="PNG", compress_level=0)
    p.insert_image(p.rect, stream=png_buf.getvalue())
    font = fitz.Font(fontfile=str(_fonts_dir() / "BeVietnamPro-Regular.ttf"))
    tw = fitz.TextWriter(p.rect)
    tw.append((30, 60), "Bản dịch kiểm thử Sandbox Shield", font=font, fontsize=12)
    tw.write_text(p, color=(0.1, 0.1, 0.1))
    doc.save(ws_dir / "localized_draft.pdf")
    doc.close()

    blocked_dir = tmp_path / "External_Restricted_Drive"
    blocked_target = blocked_dir / "Ark Nova_VietSub_Rulebook.pdf"
    fallback_root = tmp_path / "workspace_cwd"
    fallback_root.mkdir()

    orig_write_bytes = Path.write_bytes

    def guarded_write_bytes(self: Path, data: bytes) -> int:
        if str(blocked_dir) in str(self):
            raise PermissionError("Sandbox blocked write outside workspace!")
        return orig_write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", guarded_write_bytes)

    res1 = export_final_pdf(ws_dir, blocked_target, fallback_root=fallback_root)
    expected_fb1 = fallback_root / "VietSub_Output" / "Ark Nova_VietSub_Rulebook.pdf"
    assert res1["used_sandbox_fallback"] is True
    assert Path(res1["output_path"]) == expected_fb1
    assert expected_fb1.exists()
    assert res1["file_size_bytes"] > 0
    assert res1["page_count"] == 1

    # Second export to same blocked target must auto-version (_v2) instead of overwriting
    res2 = export_final_pdf(ws_dir, blocked_target, fallback_root=fallback_root)
    expected_fb2 = fallback_root / "VietSub_Output" / "Ark Nova_VietSub_Rulebook_v2.pdf"
    assert res2["used_sandbox_fallback"] is True
    assert Path(res2["output_path"]) == expected_fb2
    assert expected_fb2.exists()


def test_quick_replace_and_offline_review_studio_endpoint(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    src_pdf = tmp_path / "TwoPage_Rules.pdf"
    doc = fitz.open()
    p1 = doc.new_page(width=450, height=320)
    p1.insert_text((40, 70), "Overview of the Clan.", fontsize=12)
    p2 = doc.new_page(width=450, height=320)
    p2.insert_text((40, 70), "Each Clan scores 3 points.", fontsize=12)
    doc.save(src_pdf)
    doc.close()

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    ws_dir, state = create_or_load_workspace(src_pdf, out_dir)
    state.game_name = "Clan Tactics"
    state.doc_type = "Rulebook"

    pages = [
        PageInfo(page_number=1, width_pt=450, height_pt=320, page_kind="VECTOR"),
        PageInfo(page_number=2, width_pt=450, height_pt=320, page_kind="VECTOR"),
    ]
    blocks = [
        TextBlockRecord(
            block_id="P01-001",
            str_id="S0001",
            page_number=1,
            category="body",
            source_text="Overview of the Clan.",
            bbox_pt=BBoxPt(x=36, y=52, width=340, height=40),
            font_size_pt=12.0,
        ),
        TextBlockRecord(
            block_id="P02-001",
            str_id="S0002",
            page_number=2,
            category="body",
            source_text="Each Clan scores 3 points.",
            bbox_pt=BBoxPt(x=36, y=52, width=340, height=40),
            font_size_pt=12.0,
        ),
    ]
    _write_ws_files(
        ws_dir,
        pages=pages,
        blocks=blocks,
        translations={
            "S0001": "Tổng quan về Gia tộc trong trò chơi.",
            "S0002": "Mỗi Gia tộc nhận ngay 3 điểm chiến thắng.",
        },
    )

    cleaned_pdf = clean_pdf_pages(src_pdf, ws_dir)
    render_localized_pages(cleaned_pdf, ws_dir, _fonts_dir())

    # 1. Test 0-Token apply_quick_replace across pages
    rep_info = apply_quick_replace(ws_dir, "Gia tộc", "Bộ tộc")
    assert rep_info["replaced_count"] == 2
    assert rep_info["affected_pages"] == [1, 2]

    # Re-render and verify immediate update in PDF
    render_localized_pages(cleaned_pdf, ws_dir, _fonts_dir())
    with fitz.open(ws_dir / "localized_draft.pdf") as rdoc:
        p1_txt = rdoc[0].get_text("text")
        p2_txt = rdoc[1].get_text("text")
        assert "Bộ tộc" in p1_txt and "Gia tộc" not in p1_txt
        assert "Bộ tộc" in p2_txt and "Gia tộc" not in p2_txt

    # 2. Test static Review_Studio.html generation & local HTTP POST /api/save-and-export
    studio_html = generate_static_review_html(ws_dir)
    assert studio_html.exists()
    html_content = studio_html.read_text(encoding="utf-8")
    assert "VietSub Review Studio" in html_content
    assert "Bộ tộc" in html_content

    server = create_studio_server(ws_dir, _fonts_dir(), port=0)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        post_body = json.dumps(
            {
                "layout_overrides": {
                    "P02-001": {
                        "dx_pt": 3.0,
                        "dy_pt": -1.5,
                        "width_delta_pt": 10.0,
                        "font_scale": 0.98,
                        "custom_text": "Mỗi Liên minh huyền thoại ghi 5 điểm vinh quang!",
                    }
                }
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/save-and-export",
            data=post_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 200
            resp_json = json.loads(resp.read().decode("utf-8"))
            assert resp_json["ok"] is True
            assert resp_json["elapsed_ms"] < 3000
            exported_file = Path(resp_json["output_path"])
            assert exported_file.exists()

        with fitz.open(exported_file) as edoc:
            assert "Mỗi Liên minh huyền thoại ghi 5 điểm vinh quang!" in edoc[1].get_text("text")
    finally:
        server.shutdown()
        server.server_close()


def test_exception_only_vision_qa_flagging_and_scan_inpaint(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    # Create a 1-page SCAN-like PDF with baked raster text
    src_pdf = tmp_path / "Scan_Page.pdf"
    img = Image.new("RGB", (600, 400), (242, 236, 222))
    img_buf = io.BytesIO()
    img.save(img_buf, format="JPEG", quality=92)

    doc = fitz.open()
    p = doc.new_page(width=300.0, height=200.0)
    p.insert_image(p.rect, stream=img_buf.getvalue())
    p.insert_text((30, 50), "TINY BOX", fontsize=10, color=(0.1, 0.1, 0.1))
    doc.save(src_pdf)
    doc.close()

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    ws_dir, _ = create_or_load_workspace(src_pdf, out_dir)

    pages = [PageInfo(page_number=1, width_pt=300.0, height_pt=200.0, page_kind="SCAN")]
    blocks = [
        TextBlockRecord(
            block_id="P01-001",
            str_id="S0001",
            page_number=1,
            category="body",
            source_text="TINY BOX",
            # Deliberately tiny box height (14pt) with very long translation to trigger auto-scale=0.84 + overflow flag
            bbox_pt=BBoxPt(x=25, y=38, width=80, height=14),
            font_size_pt=11.0,
        )
    ]
    _write_ws_files(
        ws_dir,
        pages=pages,
        blocks=blocks,
        translations={
            "S0001": "Đoạn văn bản tiếng Việt cực kỳ dài vượt quá khung nhỏ hẹp để kích hoạt cờ kiểm tra thị giác tự động.",
        },
    )

    cleaned_pdf = clean_pdf_pages(src_pdf, ws_dir)
    qa_res = render_localized_pages(cleaned_pdf, ws_dir, _fonts_dir())

    assert qa_res["flagged_pages"] == [1]
    comp_webp = ws_dir / "comparisons" / "flagged_page_001.webp"
    assert comp_webp.exists() and comp_webp.stat().st_size > 0


def test_hybrid_textured_inpaint_subset_pages_and_rotated_banner(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    rng = np.random.default_rng(42)
    parchment = rng.integers(205, 240, size=(500, 400, 3), dtype=np.uint8)
    # Paint dark simulated baked-in raster strokes inside y=80..120, x=50..220
    parchment[90:108, 60:200] = (30, 25, 20)
    tex_buf = io.BytesIO()
    Image.fromarray(parchment).save(tex_buf, format="PNG")

    src_pdf = tmp_path / "Hybrid_Spread.pdf"
    doc = fitz.open()
    # Page 1: HYBRID with textured raster background + rotated vertical sidebar
    p1 = doc.new_page(width=400.0, height=500.0)
    p1.insert_image(p1.rect, stream=tex_buf.getvalue())
    # Page 2: Skipped in preview
    p2 = doc.new_page(width=400.0, height=500.0)
    p2.insert_text((40, 80), "Skipped page 2", fontsize=12)
    # Page 3: Landscape spread page with serif italic flavor text
    p3 = doc.new_page(width=800.0, height=500.0)
    p3.insert_text((60, 100), "Ancient chronicle flavor text.", fontsize=12)
    doc.save(src_pdf)
    doc.close()

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    ws_dir, _ = create_or_load_workspace(src_pdf, out_dir)

    pages = [
        PageInfo(page_number=1, width_pt=400.0, height_pt=500.0, page_kind="HYBRID"),
        PageInfo(page_number=2, width_pt=400.0, height_pt=500.0, page_kind="VECTOR"),
        PageInfo(page_number=3, width_pt=800.0, height_pt=500.0, page_kind="VECTOR", is_spread=True),
    ]
    blocks = [
        TextBlockRecord(
            block_id="P01-001",
            str_id="S0001",
            page_number=1,
            category="body",
            source_text="Baked raster text",
            bbox_pt=BBoxPt(x=50, y=80, width=180, height=40),
            font_size_pt=11.0,
        ),
        TextBlockRecord(
            block_id="P01-002",
            str_id="S0002",
            page_number=1,
            category="banner",
            source_text="SETUP PHASE",
            bbox_pt=BBoxPt(x=365, y=140, width=26, height=220),
            font_size_pt=13.0,
            is_bold=True,
            alignment="center",
            rotation_deg=90.0,
        ),
        TextBlockRecord(
            block_id="P03-001",
            str_id="S0003",
            page_number=3,
            category="flavor",
            source_text="Ancient chronicle flavor text.",
            bbox_pt=BBoxPt(x=55, y=85, width=420, height=45),
            font_size_pt=12.0,
            is_serif=True,
            is_italic=True,
        ),
    ]
    _write_ws_files(
        ws_dir,
        pages=pages,
        blocks=blocks,
        translations={
            "S0001": "Văn bản phục dựng mượt trên nền giấy cổ.",
            "S0002": "GIAI ĐOẠN CHUẨN BỊ",
            "S0003": "Biên niên sử cổ đại ghi chép truyền thuyết vùng đất mới.",
        },
    )

    # Preview subset [1, 3]
    cleaned_pdf = clean_pdf_pages(src_pdf, ws_dir, page_numbers=[1, 3])
    qa_res = render_localized_pages(cleaned_pdf, ws_dir, _fonts_dir(), page_numbers=[1, 3])
    assert qa_res["rendered_pages"] == [1, 3]

    with fitz.open(ws_dir / "localized_draft.pdf") as rdoc:
        assert len(rdoc) == 2
        assert abs(rdoc[0].rect.width - 400.0) < 0.5
        assert abs(rdoc[1].rect.width - 800.0) < 0.5  # Spread dimensions preserved
        p1_txt = " ".join(rdoc[0].get_text("text").split())
        p3_txt = " ".join(rdoc[1].get_text("text").split())
        assert "Văn bản phục dựng mượt trên nền giấy cổ." in p1_txt
        assert "GIAI ĐOẠN CHUẨN BỊ" in p1_txt
        assert "Biên niên sử cổ đại ghi chép truyền thuyết vùng đất mới." in p3_txt


def test_single_line_column_expansion_dot_leader_reflow_and_alignment_override(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    src_pdf = tmp_path / "Typesetter_V11_Features.pdf"
    doc = fitz.open()
    page = doc.new_page(width=612.0, height=792.0)
    page.insert_text((128, 60), "SETUP", fontsize=18, fontname="hebo")
    page.insert_text((36, 95), "Body column prose anchor line.", fontsize=10)
    page.insert_text((36, 155), "Add a Card to the Crisis . . . . . . . 11", fontsize=10)
    page.insert_text((340, 95), "Right column tag", fontsize=10)
    doc.save(src_pdf)
    doc.close()

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    ws_dir, _ = create_or_load_workspace(src_pdf, out_dir)

    pages = [PageInfo(page_number=1, width_pt=612.0, height_pt=792.0, page_kind="VECTOR")]
    blocks = [
        # Tight 48pt centered heading above wide left column (x=36..280)
        TextBlockRecord(
            block_id="P01_B001",
            str_id="S0001",
            page_number=1,
            category="HEADING",
            source_text="SETUP",
            bbox_pt=BBoxPt(x=134.0, y=42.0, width=48.0, height=22.0),
            font_size_pt=18.0,
            is_bold=True,
            alignment="center",
        ),
        # Body column anchor defining the column interval (36..280)
        TextBlockRecord(
            block_id="P01_B002",
            str_id="S0002",
            page_number=1,
            category="BODY",
            source_text="Body column prose anchor line establishing the column width.",
            bbox_pt=BBoxPt(x=36.0, y=82.0, width=244.0, height=40.0),
            font_size_pt=10.0,
        ),
        # Dot-leader index row whose Vietnamese label is wider than English
        TextBlockRecord(
            block_id="P01_B003",
            str_id="S0003",
            page_number=1,
            category="BODY",
            source_text="Add a Card to the Crisis . . . . . . . . . . . . . . . . . . 11",
            bbox_pt=BBoxPt(x=36.0, y=144.0, width=244.0, height=13.0),
            font_size_pt=10.0,
            is_serif=True,
        ),
        # Right-column block that will be forced right-aligned via layout_overrides.json
        TextBlockRecord(
            block_id="P01_B004",
            str_id="S0004",
            page_number=1,
            category="BODY",
            source_text="Right column tag",
            bbox_pt=BBoxPt(x=340.0, y=82.0, width=220.0, height=16.0),
            font_size_pt=10.0,
            alignment="left",
        ),
    ]
    _write_ws_files(
        ws_dir,
        pages=pages,
        blocks=blocks,
        translations={
            "S0001": "THIẾT LẬP TRÒ CHƠI",
            "S0002": "Đoạn văn bản chính xác định độ rộng chuẩn của cột trái trong sách luật.",
            "S0003": "Thêm Thẻ Vào Khủng Hoảng . . . . . . . . . . . . . . . . . . 11",
            "S0004": "Ghi chú căn phải",
        },
    )
    (ws_dir / "layout_overrides.json").write_text(
        json.dumps({"P01_B004": {"alignment": "right"}}, indent=2),
        encoding="utf-8",
    )

    cleaned_pdf = clean_pdf_pages(src_pdf, ws_dir)
    qa_res = render_localized_pages(cleaned_pdf, ws_dir, _fonts_dir())
    assert qa_res["auto_pass_pages"] == [1]

    qa_report = json.loads((ws_dir / "06_Visual_QA_Report.json").read_text(encoding="utf-8"))
    by_id = {b["block_id"]: b for b in qa_report["pages"][0]["blocks"]}

    # Tight heading expanded cleanly into column whitespace on 1 single line without overflow/collision
    assert by_id["P01_B001"]["line_count"] == 1
    assert by_id["P01_B001"]["overflow"] is False
    assert by_id["P01_B001"]["collided"] is False
    assert by_id["P01_B001"]["rendered_bbox"]["width"] > 120.0

    # Dot-leader row dynamically reflowed dots to stay on 1 crisp line with 0 overflow
    assert by_id["P01_B003"]["line_count"] == 1
    assert by_id["P01_B003"]["overflow"] is False

    # Right alignment override positioned text near right edge of box (x=340..560)
    assert by_id["P01_B004"]["rendered_bbox"]["x"] > 450.0


def test_partial_pages_rerender_preserves_other_pages_and_cli_reclean(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    src_pdf = tmp_path / "ThreePage_Partial.pdf"
    doc = fitz.open()
    for pno in (1, 2, 3):
        p = doc.new_page(width=420.0, height=300.0)
        p.insert_text((40, 80), f"Original English page {pno}.", fontsize=12)
    doc.save(src_pdf)
    doc.close()

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    ws_dir, _ = create_or_load_workspace(src_pdf, out_dir)

    pages = [PageInfo(page_number=i, width_pt=420.0, height_pt=300.0, page_kind="VECTOR") for i in (1, 2, 3)]
    blocks = [
        TextBlockRecord(
            block_id=f"P0{i}_B001",
            str_id=f"S000{i}",
            page_number=i,
            category="BODY",
            source_text=f"Original English page {i}.",
            bbox_pt=BBoxPt(x=36.0, y=64.0, width=320.0, height=30.0),
            font_size_pt=12.0,
        )
        for i in (1, 2, 3)
    ]
    _write_ws_files(
        ws_dir,
        pages=pages,
        blocks=blocks,
        translations={
            "S0001": "Trang một tiếng Việt bản đầu.",
            "S0002": "Trang hai bản cũ cần sửa.",
            "S0003": "Trang ba tiếng Việt bản đầu.",
        },
    )

    # Full initial render via CLI
    assert cli_main(["render", "--workspace", str(ws_dir)]) == 0
    with fitz.open(ws_dir / "localized_draft.pdf") as d0:
        assert len(d0) == 3
        assert "Trang hai bản cũ cần sửa." in d0[1].get_text("text")

    # Edit only page 2 translation and run partial --pages 2 with --reclean
    tmap = json.loads((ws_dir / "translations_map.json").read_text(encoding="utf-8"))
    tmap["S0002"] = "Trang hai đã cập nhật mới hoàn toàn."
    (ws_dir / "translations_map.json").write_text(
        json.dumps(tmap, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    assert cli_main(["render", "--workspace", str(ws_dir), "--pages", "2", "--reclean"]) == 0

    # cleaned_base.pdf MUST still contain all 3 pages (never truncated to 1 page!)
    with fitz.open(ws_dir / "cleaned_base.pdf") as cd:
        assert len(cd) == 3

    # localized_draft.pdf MUST preserve all 3 pages with page 1 & 3 untouched and page 2 updated
    with fitz.open(ws_dir / "localized_draft.pdf") as d1:
        assert len(d1) == 3
        assert "Trang một tiếng Việt bản đầu." in d1[0].get_text("text")
        assert "Trang hai đã cập nhật mới hoàn toàn." in d1[1].get_text("text")
        assert "Trang ba tiếng Việt bản đầu." in d1[2].get_text("text")

