from __future__ import annotations

from pathlib import Path

from vietsub_kit.io_helper import parse_dragged_path, resolve_output_dir
from vietsub_kit.models import GlossaryDoc, GlossaryTerm
from vietsub_kit.naming import (
    build_output_filename,
    infer_game_and_doctype,
    resolve_non_colliding_path,
)
from vietsub_kit.workspace import (
    create_or_load_workspace,
    load_matching_glossary,
    save_job_state,
    save_user_glossary,
)


def test_parse_dragged_path_variants(tmp_path: Path) -> None:
    pdf_file = tmp_path / "Folder ( DONE)" / "My Rulebook.pdf"
    pdf_file.parent.mkdir(parents=True)
    pdf_file.write_bytes(b"%PDF-1.4 dummy")

    # PowerShell '&' single-quote drag format
    ps_drag = f"& '{pdf_file}'"
    assert parse_dragged_path(ps_drag) == pdf_file

    # Double-quoted drag format
    assert parse_dragged_path(f'"{pdf_file}"') == pdf_file

    # file:/// URI with percent-encoded spaces and parentheses
    uri = pdf_file.as_uri()
    assert parse_dragged_path(uri).resolve() == pdf_file.resolve()

    # Default output directory resolves right next to input PDF
    assert resolve_output_dir(pdf_file, None) == pdf_file.parent.resolve()
    assert resolve_output_dir(pdf_file, "cùng thư mục") == pdf_file.parent.resolve()


def test_naming_and_non_colliding_versioning(tmp_path: Path) -> None:
    fname = build_output_filename("Wingspan: European Expansion", "Rulebook")
    assert fname == "Wingspan - European Expansion_VietSub_Rulebook.pdf"

    first_path = resolve_non_colliding_path(tmp_path, fname)
    assert first_path == tmp_path / fname
    first_path.write_bytes(b"v1")

    second_path = resolve_non_colliding_path(tmp_path, fname)
    assert second_path == tmp_path / "Wingspan - European Expansion_VietSub_Rulebook_v2.pdf"


def test_infer_game_and_doctype() -> None:
    game, doc_type = infer_game_and_doctype(
        ["W I N G S P A N", "European Expansion", "Rulebook"],
        "WS_EE_Rulebook_r4_compressed",
        page_count=12,
    )
    assert game == "Wingspan"
    assert doc_type == "Expansion Rulebook"

    game2, doc_type2 = infer_game_and_doctype(
        ["ARK NOVA", "Card & Icon Appendix"],
        "Ark_Nova_Appendix_EN",
        page_count=24,
    )
    assert game2 == "Ark Nova"
    assert doc_type2 == "Appendix"


def test_infer_game_and_doctype_word_boundaries_and_cover_callouts() -> None:
    # "aid" inside "plaidhatgames.com" MUST NOT trigger Player Aid, and "Stop!" / URLs must be skipped
    game, doc_type = infer_game_and_doctype(
        ["Stop!", "Read This First!", "www.plaidhatgames.com", "A Crossroads Game"],
        "Dead of Winter A Crossroads Game (2014)_RuleBook",
        page_count=20,
    )
    assert game == "Dead of Winter A Crossroads Game"
    assert doc_type == "Rulebook"

    # Explicit standalone "Player Aid" still classifies accurately
    game_aid, doc_type_aid = infer_game_and_doctype(
        ["DEAD OF WINTER", "Player Aid & Turn Summary"],
        "Dead_of_Winter_Player_Aid",
        page_count=2,
    )
    assert game_aid == "Dead Of Winter"
    assert doc_type_aid == "Player Aid"


def test_workspace_resume_and_user_glossary_inheritance(tmp_path: Path, monkeypatch) -> None:
    kit_home = tmp_path / "kit_home"
    monkeypatch.setenv("VIETSUB_KIT_HOME", str(kit_home))

    sample_pdf = tmp_path / "Ark_Nova_Rules.pdf"
    sample_pdf.write_bytes(b"%PDF-1.4 test content")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    ws1, state1 = create_or_load_workspace(sample_pdf, out_dir)
    state1.completed_batches = ["batch_001.tsv", "batch_002.tsv"]
    save_job_state(ws1, state1)

    # Simulate resuming in a different Agent (Claude -> Codex)
    ws2, state2 = create_or_load_workspace(sample_pdf, out_dir)
    assert ws2 == ws1
    assert state2.completed_batches == ["batch_001.tsv", "batch_002.tsv"]

    # Save glossary for base game and verify expansion inherits it automatically
    glossary = GlossaryDoc(
        game_title="Ark Nova",
        game_slug="ark-nova",
        terms=[
            GlossaryTerm(source_term="Appeal", target_vi="Điểm Thu Hút", policy="TRANSLATE_VI"),
            GlossaryTerm(source_term=" Silver Lake ", target_vi="Silver Lake", policy="KEEP_ORIGINAL"),
        ],
    )
    save_user_glossary(glossary)

    inherited = load_matching_glossary("Ark Nova: Marine Worlds Expansion", bundled_dir=tmp_path / "empty")
    assert inherited is not None
    assert inherited.game_title == "Ark Nova"
    assert any(t.policy == "KEEP_ORIGINAL" for t in inherited.terms)
