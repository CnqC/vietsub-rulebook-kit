from __future__ import annotations

import json
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:
    import fitz

from vietsub_kit.cli import main as cli_main
from vietsub_kit.demo_builder import build_demo_mini_rulebook


def test_cli_doctor_and_install_agents(tmp_path: Path, monkeypatch, capsys) -> None:
    kit_home = tmp_path / "kit_home"
    fake_user_home = tmp_path / "user_home"
    fake_user_home.mkdir()
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(kit_home))

    rc = cli_main(["doctor"])
    assert rc == 0
    doc_out = json.loads(capsys.readouterr().out)
    assert doc_out["status"] == "OK"
    assert doc_out["fonts_ok"] is True
    assert doc_out["vietnamese_diacritics_ok"] is True

    rc_inst = cli_main(
        [
            "install-agents",
            "--kit-home",
            str(kit_home),
            "--target-home",
            str(fake_user_home),
        ]
    )
    assert rc_inst == 0
    inst_out = json.loads(capsys.readouterr().out)
    assert inst_out["status"] == "OK"
    assert (fake_user_home / ".claude" / "commands" / "vietsub.md").exists()
    assert (fake_user_home / ".gemini" / "config" / "skills" / "vietsub" / "SKILL.md").exists()
    assert (fake_user_home / ".codex" / "skills" / "vietsub" / "SKILL.md").exists()
    assert (fake_user_home / ".cursor" / "rules" / "vietsub.mdc").exists()


def test_cli_demo_end_to_end_and_zero_token_replace(tmp_path: Path, monkeypatch, capsys) -> None:
    kit_home = tmp_path / "kit_home"
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(kit_home))

    out_dir = tmp_path / "demo_out"
    rc = cli_main(["demo", "--out-dir", str(out_dir)])
    assert rc == 0
    demo_res = json.loads(capsys.readouterr().out)
    assert demo_res["status"] == "DEMO_COMPLETED"
    assert demo_res["qa_passed"] is True

    out_pdf = Path(demo_res["output_pdf"])
    assert out_pdf.exists()
    assert out_pdf.name == "Skyward Sanctuaries_VietSub_Rulebook.pdf"

    # Verify Vietnamese diacritics, preserved card names, and protected card mockup zone!
    doc = fitz.open(str(out_pdf))
    assert len(doc) == 2
    p1_text = doc[0].get_text("text")
    p2_text = doc[1].get_text("text")
    doc.close()

    assert "LƯỢT NGƯỜI CHƠI" in p1_text
    assert "GIẢI PHẪU LÁ BÀI" in p1_text
    # Physical card names on Page 2 MUST remain original English for player lookup!
    assert "Azure Starling" in p2_text
    assert "Crimson Sunbird" in p2_text
    assert "Golden Pheasant" in p2_text

    # Test 0-Token post-edit CLI (`vietsub replace`)
    rc_rep = cli_main(["replace", "--old", "khay trưng bày", "--new", "bàn trưng bày"])
    assert rc_rep == 0
    rep_res = json.loads(capsys.readouterr().out)
    assert rep_res["replaced_count"] >= 1

    doc2 = fitz.open(str(out_pdf))
    updated_p1 = doc2[0].get_text("text")
    doc2.close()
    assert "bàn trưng bày" in updated_p1


def test_cli_preview_mode_and_status_resume(tmp_path: Path, monkeypatch, capsys) -> None:
    kit_home = tmp_path / "kit_home"
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(kit_home))

    sample_pdf = tmp_path / "My_Sample_Rules.pdf"
    build_demo_mini_rulebook(sample_pdf)

    # Drag-and-drop PowerShell quoted path + --preview 1
    rc_init = cli_main(["init", "--input", f"& '{sample_pdf}'", "--preview", "1"])
    assert rc_init == 0
    init_res = json.loads(capsys.readouterr().out)
    assert init_res["processed_pages"] == 1
    assert "Preview_1Trang.pdf" in init_res["proposed_filename"]

    rc_lock = cli_main(["lock-glossary", "--game-name", "Skyward Sanctuaries", "--doc-type", "Rulebook"])
    assert rc_lock == 0
    capsys.readouterr()

    rc_stat = cli_main(["status"])
    assert rc_stat == 0
    stat_res = json.loads(capsys.readouterr().out)
    assert stat_res["glossary_locked"] is True
    assert stat_res["preview_pages"] == 1
