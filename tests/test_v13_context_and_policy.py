from __future__ import annotations

import json
from pathlib import Path

import pymupdf as fitz

from vietsub_kit.cli import main as cli_main
from vietsub_kit.entity_guard import classify_auto_locked_string
from vietsub_kit.extractor import extract_pdf, merge_batch_tsv
from vietsub_kit.models import GameContextProfile, GlossaryDoc, GlossaryTerm, TextBlockRecord
from vietsub_kit.verifier import verify_translations
from vietsub_kit.workspace import create_or_load_workspace


def test_init_generates_game_context_profile_and_section_paths_in_batches(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    pdf_path = tmp_path / "Dead_of_Winter_Mini.pdf"
    doc = fitz.open()
    p = doc.new_page(width=500.0, height=600.0)
    p.insert_text((45.0, 55.0), "DEAD OF WINTER", fontsize=20.0, fontname="hebo")
    p.insert_text((45.0, 95.0), "COMPONENTS", fontsize=15.0, fontname="hebo")
    p.insert_text(
        (45.0, 120.0),
        "Each colony starts with 2 Education tokens and 3 Food tokens.",
        fontsize=10.0,
        fontname="helv",
    )
    p.insert_text((45.0, 175.0), "SURVIVOR PHASE", fontsize=15.0, fontname="hebo")
    p.insert_text(
        (45.0, 200.0),
        "Spend 1 Education token to draw 1 item card from the library deck.",
        fontsize=10.0,
        fontname="helv",
    )
    doc.save(pdf_path)
    doc.close()

    ws_dir, _ = create_or_load_workspace(pdf_path, tmp_path / "out")
    summary = extract_pdf(pdf_path, ws_dir)

    profile_path = ws_dir / "02_Game_Context_Profile.json"
    assert profile_path.exists()
    assert summary["context_profile_path"] == str(profile_path)
    profile = GameContextProfile.from_dict(json.loads(profile_path.read_text(encoding="utf-8")))
    assert profile.game_title
    assert any("COMPONENTS" in s for s in profile.section_outline)
    assert any("SURVIVOR PHASE" in s for s in profile.section_outline)

    blocks = [
        TextBlockRecord.from_dict(b)
        for b in json.loads((ws_dir / "layout_boxes.json").read_text(encoding="utf-8"))["blocks"]
    ]
    comp_blk = next(b for b in blocks if "Each colony starts" in b.source_text)
    phase_blk = next(b for b in blocks if "Spend 1 Education" in b.source_text)
    assert "COMPONENTS" in comp_blk.section_path
    assert "SURVIVOR PHASE" in phase_blk.section_path

    batch_lines = (ws_dir / "batches" / "batch_001.tsv").read_text(encoding="utf-8").splitlines()
    assert batch_lines[0] == "str_id\tcategory\tsection_path\tsource_text"
    phase_row = next(line for line in batch_lines[1:] if "Spend 1 Education" in line)
    parts = phase_row.split("\t")
    assert len(parts) == 4
    assert "SURVIVOR PHASE" in parts[2]


def test_component_label_policy_auto_locks_standalone_and_enforces_in_sentences(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    glossary = GlossaryDoc(
        game_title="Dead of Winter",
        game_slug="dead-of-winter",
        physical_card_lock=True,
        terms=[
            GlossaryTerm(
                source_term="Education",
                target_vi="Education (token)",
                policy="COMPONENT_LABEL",
                category="Token",
                component_type="token",
                context_note="Token tri thức / sách có in chữ Education trên mặt vật phẩm",
            ),
            GlossaryTerm(
                source_term="Servant",
                target_vi="Thuộc Hạ",
                policy="CONTEXTUAL_VI",
                category="Component",
            ),
            GlossaryTerm(
                source_term="Sparky",
                target_vi="Sparky",
                policy="KEEP_ORIGINAL",
                category="Character",
            ),
        ],
    )

    # Standalone printed component token auto-locks to Approach-A formatted label
    is_locked, locked_val, reason = classify_auto_locked_string("Education", "CALLOUT", glossary)
    assert is_locked is True
    assert locked_val == "Education (token)"
    assert reason == "GLOSSARY_COMPONENT_LABEL"

    # Full sentence stays unlocked so translator integrates it naturally
    sent_locked, _, _ = classify_auto_locked_string(
        "Collect 1 Education token with Sparky.", "BODY", glossary
    )
    assert sent_locked is False

    ws_dir = tmp_path / "ws_policy"
    ws_dir.mkdir()
    (ws_dir / "03_Terminology_Glossary.json").write_text(
        json.dumps(glossary.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (ws_dir / "strings_unique.tsv").write_text(
        "str_id\tcategory\tauto_locked\tsource_text\n"
        "S0001\tBODY\tfalse\tCollect 1 Education token with Sparky.\n",
        encoding="utf-8",
    )

    # Translating away "Education" without preserving printed token name MUST fail COMPONENT_LABEL_VIOLATION
    (ws_dir / "translations_map.json").write_text(
        json.dumps({"S0001": "Thu thập 1 token Giáo dục cùng Sparky."}, ensure_ascii=False),
        encoding="utf-8",
    )
    bad_qa = verify_translations(ws_dir)
    assert bad_qa["passed"] is False
    assert any(err["code"] == "COMPONENT_LABEL_VIOLATION" for err in bad_qa["errors"])

    # Keeping Approach-A "Education (token)" MUST PASS
    (ws_dir / "translations_map.json").write_text(
        json.dumps({"S0001": "Thu thập 1 Education (token) cùng Sparky."}, ensure_ascii=False),
        encoding="utf-8",
    )
    good_qa = verify_translations(ws_dir)
    assert good_qa["passed"] is True
    assert good_qa["errors"] == []


def test_merge_batch_and_demo_compatible_with_4col_batches(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(tmp_path / "kit_home"))

    ws_dir = tmp_path / "ws_merge"
    ws_dir.mkdir()
    vi_file = ws_dir / "batch_001.vi.tsv"
    vi_file.write_text(
        "str_id\ttarget_vi\n"
        "S0001\tBản dịch 2 cột chuẩn\n"
        "S0002\tBODY\tBản dịch 3 cột tương thích\n"
        "S0003\tBODY\tSETUP\tBản dịch 4 cột có ngữ cảnh\n",
        encoding="utf-8",
    )
    merged = merge_batch_tsv(ws_dir, vi_file)
    assert merged == 3
    tmap = json.loads((ws_dir / "translations_map.json").read_text(encoding="utf-8"))
    assert tmap["S0001"] == "Bản dịch 2 cột chuẩn"
    assert tmap["S0002"] == "Bản dịch 3 cột tương thích"
    assert tmap["S0003"] == "Bản dịch 4 cột có ngữ cảnh"

    # End-to-end demo CLI MUST still work cleanly with 4-column batch TSV
    out_dir = tmp_path / "demo_v13_out"
    rc = cli_main(["demo", "--out-dir", str(out_dir)])
    assert rc == 0
    demo_res = json.loads(capsys.readouterr().out)
    assert demo_res["status"] == "DEMO_COMPLETED"
    assert demo_res["qa_passed"] is True
