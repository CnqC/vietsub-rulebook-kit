from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz

from vietsub_kit import __version__
from vietsub_kit.cleaner import clean_pdf_pages
from vietsub_kit.demo_builder import build_demo_mini_rulebook
from vietsub_kit.exporter import export_final_pdf
from vietsub_kit.extractor import extract_pdf_to_workspace, merge_batch_tsv
from vietsub_kit.installer import create_cli_wrappers, install_global_adapters, sync_kit_bundle
from vietsub_kit.io_helper import (
    parse_dragged_path,
    pick_folder_gui,
    pick_pdf_gui,
    resolve_output_dir,
)
from vietsub_kit.models import GameContextProfile, GlossaryDoc, JobState
from vietsub_kit.naming import build_output_filename, resolve_non_colliding_path, slugify_game_name
from vietsub_kit.studio import apply_quick_replace, generate_static_review_html, serve_studio
from vietsub_kit.typesetter import render_localized_pages
from vietsub_kit.verifier import verify_translations
from vietsub_kit.visual_qa import verify_workspace_layout
from vietsub_kit.workspace import (
    cleanup_stale_workspaces,
    create_or_load_workspace,
    get_bundled_root,
    get_kit_home,
    load_latest_workspace,
    load_matching_glossary,
    save_job_state,
    save_user_glossary,
)


def _resolve_workspace(raw_ws: str | None) -> tuple[Path, JobState]:
    if raw_ws:
        ws_dir = parse_dragged_path(raw_ws).resolve()
        state_file = ws_dir / "progress.json"
        if not state_file.exists():
            raise FileNotFoundError(
                f"Không tìm thấy tiến độ làm việc tại '{ws_dir}'. Hãy chạy 'vietsub init --input <file.pdf>' trước."
            )
        state = JobState.from_dict(json.loads(state_file.read_text(encoding="utf-8")))
        return ws_dir, state

    latest = load_latest_workspace()
    if latest is None:
        raise FileNotFoundError(
            "Chưa có phiên dịch nào đang mở. Hãy gõ '/vietsub' và kéo thả file PDF cần dịch vào khung chat!"
        )
    return latest


def _print_json(payload: dict[str, Any]) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def cmd_doctor(_args: argparse.Namespace) -> int:
    root = get_bundled_root()
    fonts_dir = root / "fonts"
    glossaries_dir = root / "glossaries"

    required_fonts = [
        "BeVietnamPro-Regular.ttf",
        "BeVietnamPro-Bold.ttf",
        "BeVietnamPro-Italic.ttf",
        "BeVietnamPro-BoldItalic.ttf",
    ]
    missing_fonts = [f for f in required_fonts if not (fonts_dir / f).exists()]

    ocr_available = False
    try:
        import rapidocr_onnxruntime  # noqa: F401

        ocr_available = True
    except ImportError:
        ocr_available = False

    sample_vi = "Kiểm định dấu tiếng Việt: ă â đ ê ô ơ ư ậ ệ ể ữ ắ ỗ Đ"
    diacritic_ok = False
    if not missing_fonts:
        diacritic_ok = all(
            fitz.Font(fontfile=str(fonts_dir / fname)).text_length(sample_vi, fontsize=11) > 40
            for fname in required_fonts
        )

    glossary_count = len(list(glossaries_dir.glob("*.json"))) if glossaries_dir.exists() else 0
    cleaned_old = cleanup_stale_workspaces(max_age_days=14)

    status = "OK" if (not missing_fonts and diacritic_ok) else "ERROR"
    _print_json(
        {
            "status": status,
            "version": __version__,
            "kit_home": str(get_kit_home()),
            "bundled_root": str(root),
            "pymupdf_version": getattr(fitz, "__version__", "installed"),
            "fonts_ok": not missing_fonts,
            "single_family_fonts": required_fonts,
            "missing_fonts": missing_fonts,
            "vietnamese_diacritics_ok": diacritic_ok,
            "bundled_glossaries_count": glossary_count,
            "scan_ocr_installed": ocr_available,
            "stale_workspaces_cleaned": cleaned_old,
            "message_vi": (
                "Hệ thống VietSub-Rulebook-Kit sẵn sàng 100%! Bạn có thể gõ /vietsub và kéo file PDF vào ngay."
                if status == "OK"
                else f"Thiếu file font bắt buộc: {missing_fonts}"
            ),
        }
    )
    return 0 if status == "OK" else 1


def cmd_install_agents(args: argparse.Namespace) -> int:
    source_root = Path(args.source_root).resolve() if args.source_root else get_bundled_root()
    kit_home = Path(args.kit_home).resolve() if args.kit_home else get_kit_home()
    target_home = Path(args.target_home).resolve() if args.target_home else None

    copied = sync_kit_bundle(source_root, kit_home)
    wrappers = create_cli_wrappers(kit_home)
    adapters_dir = (kit_home / "adapters") if (kit_home / "adapters").exists() else (source_root / "adapters")
    adapter_result = install_global_adapters(kit_home=kit_home, adapters_dir=adapters_dir, target_home=target_home)

    _print_json(
        {
            "status": "OK",
            "kit_home": str(kit_home),
            "copied_bundles": copied,
            "wrappers": wrappers,
            "adapters": adapter_result,
            "message_vi": "Đã gắn thành công lệnh /vietsub vào các AI Agent trên máy của bạn!",
        }
    )
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    raw_input = args.input
    if not raw_input and args.gui:
        picked = pick_pdf_gui(timeout_sec=30)
        if picked is None:
            _print_json(
                {
                    "status": "NEED_INPUT",
                    "message_vi": "Chưa chọn được file qua hộp thoại (hoặc quá 30 giây). Bạn hãy kéo thả trực tiếp file PDF vào khung chat nhé!",
                }
            )
            return 1
        input_pdf = picked.resolve()
    elif raw_input:
        input_pdf = parse_dragged_path(raw_input).resolve()
    else:
        _print_json(
            {
                "status": "NEED_INPUT",
                "message_vi": "Kéo thả file PDF cần dịch vào khung chat này nhé! (Mặc định lưu ngay cạnh file gốc).",
            }
        )
        return 1

    if not input_pdf.exists() or input_pdf.suffix.lower() != ".pdf":
        _print_json(
            {
                "status": "ERROR",
                "message_vi": f"Không tìm thấy file PDF hợp lệ tại '{input_pdf}'. Bạn kiểm tra lại đường dẫn file vừa kéo vào giúp mình nhé!",
            }
        )
        return 1

    if args.gui and not args.out_dir:
        out_dir = pick_folder_gui(initial_dir=input_pdf.parent, timeout_sec=30) or input_pdf.parent
    else:
        out_dir = resolve_output_dir(input_pdf, args.out_dir)

    ws_dir, state = create_or_load_workspace(input_pdf, out_dir)
    summary = extract_pdf_to_workspace(
        input_pdf=input_pdf,
        ws_dir=ws_dir,
        batch_size=args.batch_size,
        preview_pages=args.preview,
    )

    # Reload updated state and pre-seed 03_Terminology_Glossary.json if matching game glossary exists
    state = JobState.from_dict(json.loads((ws_dir / "progress.json").read_text(encoding="utf-8")))
    if args.preview:
        state.proposed_filename = build_output_filename(
            state.game_name, state.doc_type, suffix_tag=f"Preview_{args.preview}Trang"
        )
        save_job_state(ws_dir, state)

    glossary_file = ws_dir / "03_Terminology_Glossary.json"
    matched_glossary_title = None
    if not glossary_file.exists():
        matched = load_matching_glossary(state.game_name)
        if matched is not None:
            matched_glossary_title = matched.game_title
            glossary_file.write_text(
                json.dumps(matched.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        else:
            starter = GlossaryDoc(
                game_title=state.game_name,
                game_slug=slugify_game_name(state.game_name),
                physical_card_lock=True,
                policy_notes=[
                    "Giữ nguyên 100% tên riêng lá bài vật lý (KEEP_ORIGINAL) và cột tra cứu A-Z để người chơi đối chiếu trực tiếp với bộ bài gốc.",
                    "Hướng A — COMPONENT_LABEL: Với token/thẻ có in chữ tiếng Anh trên mặt vật phẩm (VD: Education), giữ dạng 'Education (token)' để người chơi tra cứu vật phẩm thật tức thì.",
                    "Hướng A — CONTEXTUAL_VI: Với vật phẩm chỉ mang biểu tượng hình vẽ không chữ và thuật ngữ cốt truyện/cơ chế, Việt hóa giàu bản sắc đúng bối cảnh trong 02_Game_Context_Profile.json.",
                    "Các từ khóa kích hoạt in trên thẻ dùng BILINGUAL_ANCHOR ở tiêu đề giải thích luật.",
                ],
                terms=[],
            )
            glossary_file.write_text(
                json.dumps(starter.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

    summary["output_dir"] = str(out_dir)
    summary["proposed_filename"] = state.proposed_filename
    summary["proposed_output_path"] = str(resolve_non_colliding_path(out_dir, state.proposed_filename))
    summary["matched_glossary"] = matched_glossary_title
    summary["recommend_sample_preview"] = bool(summary["total_pages"] > 25 and not args.preview)
    _print_json(summary)
    return 0


def cmd_lock_glossary(args: argparse.Namespace) -> int:
    ws_dir, state = _resolve_workspace(args.workspace)
    if args.game_name:
        state.game_name = args.game_name.strip()
    if args.doc_type:
        state.doc_type = args.doc_type.strip()

    suffix = f"Preview_{state.preview_pages}Trang" if state.preview_pages else ""
    state.proposed_filename = build_output_filename(state.game_name, state.doc_type, suffix_tag=suffix)

    glossary_path = ws_dir / "03_Terminology_Glossary.json"
    if not glossary_path.exists():
        raise FileNotFoundError(f"Chưa tìm thấy file từ điển tại {glossary_path}")

    glossary = GlossaryDoc.from_dict(json.loads(glossary_path.read_text(encoding="utf-8")))
    if args.game_name:
        glossary.game_title = state.game_name
        glossary.game_slug = slugify_game_name(state.game_name)
    glossary_path.write_text(json.dumps(glossary.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    saved_user_glossary = save_user_glossary(glossary)

    profile_path = ws_dir / "02_Game_Context_Profile.json"
    if profile_path.exists():
        try:
            profile = GameContextProfile.from_dict(json.loads(profile_path.read_text(encoding="utf-8")))
            if args.game_name:
                profile.game_title = state.game_name
            if args.doc_type:
                profile.doc_type = state.doc_type
            profile.confirmed = True
            profile_path.write_text(
                json.dumps(profile.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    state.glossary_locked = True
    save_job_state(ws_dir, state)

    _print_json(
        {
            "status": "LOCKED",
            "workspace_dir": str(ws_dir),
            "game_name": state.game_name,
            "doc_type": state.doc_type,
            "proposed_filename": state.proposed_filename,
            "terms_count": len(glossary.terms),
            "physical_card_lock": glossary.physical_card_lock,
            "saved_user_glossary": str(saved_user_glossary),
        }
    )
    return 0


def cmd_merge_batch(args: argparse.Namespace) -> int:
    ws_dir, state = _resolve_workspace(args.workspace)
    batches_dir = ws_dir / "batches"

    files_to_merge: list[Path] = []
    if args.file:
        files_to_merge.append(parse_dragged_path(args.file).resolve())
    else:
        files_to_merge.extend(sorted(batches_dir.glob("*.vi.tsv")))
        files_to_merge.extend(sorted(batches_dir.glob("*_vi.tsv")))

    seen: set[Path] = set()
    total_merged = 0
    merged_files: list[str] = []
    for bf in files_to_merge:
        if bf in seen or not bf.exists():
            continue
        seen.add(bf)
        total_merged += merge_batch_tsv(ws_dir, bf)
        merged_files.append(bf.name)

    state = JobState.from_dict(json.loads((ws_dir / "progress.json").read_text(encoding="utf-8")))
    _print_json(
        {
            "status": "OK",
            "workspace_dir": str(ws_dir),
            "merged_files": merged_files,
            "merged_strings_count": total_merged,
            "completed_batches": len(state.completed_batches),
            "total_batches": state.total_batches,
        }
    )
    return 0


def cmd_verify_text(args: argparse.Namespace) -> int:
    ws_dir, _ = _resolve_workspace(args.workspace)
    report = verify_translations(ws_dir, strict_mode=args.strict)
    _print_json(report)
    return 0 if report.get("passed", False) else 2


def cmd_verify_layout(args: argparse.Namespace) -> int:
    ws_dir, _ = _resolve_workspace(args.workspace)
    page_numbers: list[int] | None = None
    if args.pages:
        page_numbers = [int(x.strip()) for x in args.pages.split(",") if x.strip()]

    report = verify_workspace_layout(
        ws_dir,
        page_numbers=page_numbers,
        force=bool(getattr(args, "force", False)),
    )
    error_count = int(report.get("error_count", 0))
    warning_count = int(report.get("warning_count", 0))
    flagged = list(report.get("flagged_visual_pages", []))
    passed = (error_count == 0 and warning_count == 0 and len(flagged) == 0) if args.strict else (error_count == 0)

    issue_counts = report.get("issue_counts_by_code", {})
    if passed:
        msg_vi = (
            f"Kiểm định thị giác 0-Token ĐẠT CHUẨN 100% ({len(report.get('checked_pages', []))} trang, 0 lỗi dàn trang)!"
        )
    else:
        summary_parts = [f"{code}: {cnt}" for code, cnt in sorted(issue_counts.items())]
        detail_str = (", ".join(summary_parts)) if summary_parts else f"cảnh báo={warning_count}"
        msg_vi = (
            f"Phát hiện {error_count} lỗi dàn trang nghiêm trọng ({detail_str}) trên các trang {flagged}. "
            f"Xem báo cáo tại {report.get('qa_report_path')} và ảnh đối chiếu trong comparisons/."
        )

    out_payload = {
        "status": "PASS" if passed else "FAIL",
        "passed": passed,
        "strict": bool(args.strict),
        "cache_hit": bool(report.get("cache_hit", False)),
        "workspace_dir": str(ws_dir),
        "checked_pages": report.get("checked_pages", []),
        "error_count": error_count,
        "warning_count": warning_count,
        "issue_counts_by_code": issue_counts,
        "flagged_visual_pages": flagged,
        "auto_pass_pages": report.get("auto_pass_pages", []),
        "qa_report_path": report.get("qa_report_path", ""),
        "message_vi": msg_vi,
    }
    _print_json(out_payload)
    return 0 if passed else 2


def cmd_render(args: argparse.Namespace) -> int:
    ws_dir, state = _resolve_workspace(args.workspace)
    input_pdf = Path(state.input_pdf)
    if not input_pdf.exists():
        raise FileNotFoundError(f"Không tìm thấy file PDF gốc tại: {input_pdf}")

    page_numbers: list[int] | None = None
    if args.pages:
        page_numbers = [int(x.strip()) for x in args.pages.split(",") if x.strip()]
    elif state.preview_pages:
        page_numbers = list(range(1, state.preview_pages + 1))

    cleaned_pdf = ws_dir / "cleaned_base.pdf"
    idx_path = ws_dir / "cleaned_pages_index.json"
    needs_clean = bool(getattr(args, "reclean", False)) or (not cleaned_pdf.exists())
    if not needs_clean and idx_path.exists():
        try:
            existing_pnos = set(int(p) for p in json.loads(idx_path.read_text(encoding="utf-8")).get("page_numbers", []))
            if page_numbers is not None and not set(page_numbers).issubset(existing_pnos):
                needs_clean = True
            elif page_numbers is None and len(existing_pnos) < state.total_pages:
                needs_clean = True
        except Exception:
            needs_clean = True

    if needs_clean:
        # Always clean the full active page set (or preview set) so partial `--pages` never truncates cleaned_base.pdf
        clean_target_pages = list(range(1, state.preview_pages + 1)) if state.preview_pages else None
        cleaned_pdf = clean_pdf_pages(input_pdf=input_pdf, ws_dir=ws_dir, page_numbers=clean_target_pages)

    fonts_dir = get_bundled_root() / "fonts"
    render_report = render_localized_pages(
        cleaned_pdf=cleaned_pdf,
        ws_dir=ws_dir,
        fonts_dir=fonts_dir,
        page_numbers=page_numbers,
    )
    _print_json(render_report)
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    ws_dir, state = _resolve_workspace(args.workspace)
    if args.output:
        target_path = parse_dragged_path(args.output).resolve()
    else:
        out_dir = Path(state.output_dir)
        filename = state.proposed_filename or build_output_filename(state.game_name, state.doc_type)
        target_path = resolve_non_colliding_path(out_dir, filename)

    result = export_final_pdf(ws_dir=ws_dir, target_path=target_path, jpeg_quality=args.jpeg_quality)
    review_html = generate_static_review_html(ws_dir)
    result["review_studio_html"] = str(review_html)
    result["message_vi"] = (
        f"Đã lưu bản dịch sang thư mục dự phòng an toàn do ổ đích bị khóa quyền: {result['output_path']}"
        if result.get("used_sandbox_fallback")
        else f"Hoàn tất! File PDF Tiếng Việt đã sẵn sàng tại: {result['output_path']}"
    )
    _print_json(result)
    return 0


def cmd_replace(args: argparse.Namespace) -> int:
    ws_dir, state = _resolve_workspace(args.workspace)
    old_text = args.old or args.pos_old
    new_text = args.new if args.new is not None else args.pos_new
    if not old_text or new_text is None:
        raise ValueError("Vui lòng cung cấp từ cũ và từ mới. Ví dụ: vietsub replace --old \"máng ăn\" --new \"khay mồi\"")

    rep = apply_quick_replace(ws_dir, old_text=old_text, new_text=new_text)
    reexported_path = ""
    if rep["replaced_count"] > 0 and not args.no_reexport and (ws_dir / "cleaned_base.pdf").exists():
        fonts_dir = get_bundled_root() / "fonts"
        page_nums = list(range(1, state.preview_pages + 1)) if state.preview_pages else None
        render_localized_pages(
            cleaned_pdf=ws_dir / "cleaned_base.pdf",
            ws_dir=ws_dir,
            fonts_dir=fonts_dir,
            page_numbers=page_nums,
        )
        target = Path(state.exported_pdf_path) if state.exported_pdf_path else (
            Path(state.output_dir) / (state.proposed_filename or "Rulebook_VietSub_Rulebook.pdf")
        )
        exp = export_final_pdf(ws_dir=ws_dir, target_path=target)
        reexported_path = exp["output_path"]

    rep["reexported_pdf_path"] = reexported_path
    rep["message_vi"] = (
        f"Đã thay thế {rep['replaced_count']} vị trí (0 Token AI) và cập nhật file PDF!"
        if rep["replaced_count"] > 0
        else f"Không tìm thấy cụm từ '{old_text}' trong bản dịch hiện tại."
    )
    _print_json(rep)
    return 0


def cmd_studio(args: argparse.Namespace) -> int:
    ws_dir, _ = _resolve_workspace(args.workspace)
    html_path = generate_static_review_html(ws_dir)
    if args.static_only:
        _print_json(
            {
                "status": "OK",
                "review_studio_html": str(html_path),
                "message_vi": f"Đã tạo trang Review Studio Offline tại: {html_path}",
            }
        )
        return 0
    fonts_dir = get_bundled_root() / "fonts"
    serve_studio(ws_dir=ws_dir, fonts_dir=fonts_dir, port=args.port)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    ws_dir, state = _resolve_workspace(args.workspace)
    batches_dir = ws_dir / "batches"
    all_batches = sorted(
        b.name for b in batches_dir.glob("batch_*.tsv") if not b.name.endswith((".vi.tsv", "_vi.tsv"))
    )
    done_vi = {
        b.name.replace(".vi.tsv", ".tsv").replace("_vi.tsv", ".tsv")
        for b in list(batches_dir.glob("*.vi.tsv")) + list(batches_dir.glob("*_vi.tsv"))
    }
    pending_batches = [b for b in all_batches if b not in done_vi]

    payload = state.to_dict()
    payload["workspace_dir"] = str(ws_dir)
    payload["pending_batches"] = pending_batches
    _print_json(payload)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    """Run a self-contained 100% deterministic demo on examples/demo_mini_rulebook.pdf so beginners see magic in seconds."""
    root = get_bundled_root()
    demo_pdf = root / "examples" / "demo_mini_rulebook.pdf"
    if not demo_pdf.exists():
        build_demo_mini_rulebook(demo_pdf)

    out_dir = Path(args.out_dir).resolve() if args.out_dir else (Path.cwd() / "VietSub_Demo_Output")
    out_dir.mkdir(parents=True, exist_ok=True)

    ws_dir, state = create_or_load_workspace(demo_pdf, out_dir)
    extract_pdf_to_workspace(input_pdf=demo_pdf, ws_dir=ws_dir, batch_size=80)

    state = JobState.from_dict(json.loads((ws_dir / "progress.json").read_text(encoding="utf-8")))
    state.game_name = "Skyward Sanctuaries"
    state.doc_type = "Rulebook"
    state.proposed_filename = build_output_filename(state.game_name, state.doc_type)
    save_job_state(ws_dir, state)

    # Populate sample translations preserving inline [ICON_...] and physical card names!
    demo_dict = {
        "SKYWARD SANCTUARIES": "SKYWARD SANCTUARIES",
        "Official Game Rulebook": "Sách Luật Chơi Chính Thức",
        "PLAYER TURN": "LƯỢT NGƯỜI CHƠI",
        "On your turn, you must perform 1 action from the sanctuary board.": "Trong lượt của mình, bạn bắt buộc thực hiện 1 hành động trên bàn chơi khu bảo tồn.",
        "If all 4 display slots show the same habitat, you may refresh the tray first.": "Nếu cả 4 ô trưng bày đều hiển thị cùng một môi trường sống, bạn có thể làm mới khay thẻ trước.",
        "CARD ANATOMY": "GIẢI PHẪU LÁ BÀI",
        "(1) Card Title & Habitat Banner": "(1) Tên Lá Bài & Dải Môi Trường",
        "(2) Resource Cost required to play": "(2) Chi phí Tài nguyên cần trả",
        "(3) Guardian Ability triggered on play": "(3) Kỹ năng Hộ vệ kích hoạt khi chơi",
        "GUARDIAN CARD APPENDIX": "PHỤ LỤC THẺ BÀI HỘ VỆ",
        "Cards are listed alphabetically by their printed English card name for easy lookup.": "Các thẻ bài được xếp theo bảng chữ cái tên gốc in trên thẻ để bạn tra cứu dễ dàng.",
        "Azure Starling": "Azure Starling",
        "Crimson Sunbird": "Crimson Sunbird",
        "Golden Pheasant": "Golden Pheasant",
        "WHEN ACTIVATED: Tuck 1 card from your hand behind Azure Starling to gain 2 points.": "KHI KÍCH HOẠT (WHEN ACTIVATED): Luồn 1 thẻ từ trên tay xuống dưới thẻ Azure Starling để nhận 2 điểm.",
        "WHEN PLAYED: Gain 1 nectar token from the central supply.": "KHI CHƠI (WHEN PLAYED): Nhận 1 token mật hoa từ nguồn dự trữ chung.",
        "ROUND END: Each player with at least 2 forest cards gains 1 bonus coin.": "CUỐI VÒNG (ROUND END): Mỗi người chơi có ít nhất 2 thẻ rừng được nhận 1 xu thưởng.",
    }

    for batch_file in sorted((ws_dir / "batches").glob("batch_*.tsv")):
        if batch_file.name.endswith(".vi.tsv"):
            continue
        vi_lines = []
        raw_lines = batch_file.read_text(encoding="utf-8").splitlines()
        if not raw_lines:
            continue
        header_cols = [c.strip().lower() for c in raw_lines[0].split("\t")]
        src_col_idx = header_cols.index("source_text") if "source_text" in header_cols else 2
        for raw_line in raw_lines[1:]:
            parts = raw_line.split("\t")
            if len(parts) <= src_col_idx or parts[0].strip().lower() == "str_id":
                continue
            sid, src = parts[0], "\t".join(parts[src_col_idx:])
            if "[ICON_" in src and "Pay 2" in src:
                # Preserve exact extracted inline icon token dynamically!
                import re

                tok_m = re.search(r"\[ICON_[A-Za-z0-9_]+\]", src)
                tok = tok_m.group(0) if tok_m else ""
                vi_val = f"Trả 2 {tok} để chiêu mộ 1 thẻ Hộ vệ từ khay trưng bày."
            else:
                vi_val = demo_dict.get(src, src)
            vi_lines.append(f"{sid}\t{vi_val}\n")
        vi_path = batch_file.with_suffix(".vi.tsv")
        vi_path.write_text("".join(vi_lines), encoding="utf-8")
        merge_batch_tsv(ws_dir, vi_path)

    qa = verify_translations(ws_dir)
    cleaned = clean_pdf_pages(input_pdf=demo_pdf, ws_dir=ws_dir)
    render_localized_pages(cleaned_pdf=cleaned, ws_dir=ws_dir, fonts_dir=root / "fonts")
    target_pdf = resolve_non_colliding_path(out_dir, state.proposed_filename)
    exported = export_final_pdf(ws_dir=ws_dir, target_path=target_pdf)
    review_html = generate_static_review_html(ws_dir)

    _print_json(
        {
            "status": "DEMO_COMPLETED",
            "qa_passed": qa["passed"],
            "output_pdf": exported["output_path"],
            "review_studio_html": str(review_html),
            "message_vi": f"Chạy thử thành công! Mở xem ngay file mẫu Tiếng Việt tại: {exported['output_path']}",
        }
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vietsub",
        description="VietSub-Rulebook-Kit — Công cụ dịch Rulebook Board Game sang Tiếng Việt giữ nguyên thiết kế 1:1",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="Kiểm tra sức khỏe hệ thống, Font Tiếng Việt và bộ kết nối Agent")

    p_inst = sub.add_parser("install-agents", help="Cài đặt lệnh /vietsub toàn cục vào các AI Agent trên máy")
    p_inst.add_argument("--source-root", default=None)
    p_inst.add_argument("--kit-home", default=None)
    p_inst.add_argument("--target-home", default=None)

    p_init = sub.add_parser("init", help="Phân tích PDF đầu vào, tách chữ 0-Token và chia lô dịch")
    p_init.add_argument("--input", "-i", default=None, help="Đường dẫn file PDF (hỗ trợ chuỗi kéo thả)")
    p_init.add_argument("--out-dir", "-o", default=None, help="Thư mục lưu file đầu ra (mặc định cạnh file gốc)")
    p_init.add_argument("--preview", type=int, default=None, help="Chỉ dịch thử N trang đầu tiên (VD: --preview 3)")
    p_init.add_argument("--batch-size", type=int, default=80, help="Số câu mỗi lô TSV")
    p_init.add_argument("--gui", action="store_true", help="Mở hộp thoại chọn file đồ họa TopMost (timeout 30s)")

    p_lock = sub.add_parser("lock-glossary", help="Khóa từ điển thuật ngữ & lưu bộ nhớ dòng game")
    p_lock.add_argument("--workspace", "-w", default=None)
    p_lock.add_argument("--game-name", default=None)
    p_lock.add_argument("--doc-type", default=None)

    p_merge = sub.add_parser("merge-batch", help="Gộp bản dịch lô .vi.tsv vào tiến độ chung (Checkpoint)")
    p_merge.add_argument("--workspace", "-w", default=None)
    p_merge.add_argument("--file", "-f", default=None, help="Đường dẫn file batch_XXX.vi.tsv cụ thể (tùy chọn)")

    p_ver = sub.add_parser("verify-text", help="Kiểm tra tự động 0-Token: đủ ID, số học, Icon và tên thẻ bài gốc")
    p_ver.add_argument("--workspace", "-w", default=None)
    p_ver.add_argument("--strict", action="store_true")

    p_vlay = sub.add_parser(
        "verify-layout",
        help="Kiểm định thị giác 0-Token: phát hiện chữ đè ảnh, vỡ mục lục, tràn viền và chữ ẩn",
    )
    p_vlay.add_argument("--workspace", "-w", default=None)
    p_vlay.add_argument("--pages", default=None, help="Danh sách trang cần kiểm định, VD: 1,2,6")
    p_vlay.add_argument("--strict", action="store_true", help="Tính cả cảnh báo (warning/low-scale) là lỗi")
    p_vlay.add_argument("--force", action="store_true", help="Bỏ qua cache render và quét lại toàn bộ trang")

    p_ren = sub.add_parser("render", help="Xóa chữ gốc, dàn chữ Tiếng Việt & lọc trang cần soi Vision QA")
    p_ren.add_argument("--workspace", "-w", default=None)
    p_ren.add_argument("--pages", default=None, help="Danh sách trang cần render lại, VD: 1,3,5")
    p_ren.add_argument("--reclean", action="store_true", help="Tái xóa chữ gốc (tạo lại cleaned_base.pdf) trước khi dàn trang")

    p_exp = sub.add_parser("export", help="Đóng gói file PDF Tiếng Việt cuối cùng (nén ảnh + chống lỗi Sandbox)")
    p_exp.add_argument("--workspace", "-w", default=None)
    p_exp.add_argument("--output", default=None)
    p_exp.add_argument("--jpeg-quality", type=int, default=88)

    p_rep = sub.add_parser("replace", help="Thay thế nhanh thuật ngữ hậu kỳ 0-Token và xuất lại PDF")
    p_rep.add_argument("pos_old", nargs="?", default=None)
    p_rep.add_argument("pos_new", nargs="?", default=None)
    p_rep.add_argument("--old", default=None)
    p_rep.add_argument("--new", default=None)
    p_rep.add_argument("--workspace", "-w", default=None)
    p_rep.add_argument("--no-reexport", action="store_true")

    p_stu = sub.add_parser("studio", help="Mở giao diện Review Studio trên trình duyệt để tự sửa chữ 0-Token")
    p_stu.add_argument("--workspace", "-w", default=None)
    p_stu.add_argument("--port", type=int, default=8765)
    p_stu.add_argument("--static-only", action="store_true")

    p_stat = sub.add_parser("status", help="Xem tiến độ phiên dịch gần nhất để chạy tiếp (/vietsub resume)")
    p_stat.add_argument("--workspace", "-w", default=None)

    p_demo = sub.add_parser("demo", help="Chạy dịch mẫu tự động 2 trang sách luật trong 5 giây cho người mới")
    p_demo.add_argument("--out-dir", "-o", default=None)

    return parser


COMMAND_DISPATCH = {
    "doctor": cmd_doctor,
    "install-agents": cmd_install_agents,
    "init": cmd_init,
    "lock-glossary": cmd_lock_glossary,
    "merge-batch": cmd_merge_batch,
    "verify-text": cmd_verify_text,
    "verify-layout": cmd_verify_layout,
    "render": cmd_render,
    "export": cmd_export,
    "replace": cmd_replace,
    "studio": cmd_studio,
    "status": cmd_status,
    "demo": cmd_demo,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = COMMAND_DISPATCH[args.command]
    try:
        return handler(args)
    except Exception as exc:
        _print_json(
            {
                "status": "ERROR",
                "error_type": type(exc).__name__,
                "message_vi": f"Đã xảy ra sự cố: {exc}. Bạn có thể gõ '/vietsub help' hoặc gửi thông báo này cho Agent để được xử lý tự động!",
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
