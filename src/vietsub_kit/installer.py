from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
from pathlib import Path
from typing import Any


ADAPTER_TARGETS: tuple[tuple[str, str, str], ...] = (
    ("claude/commands/vietsub.md", ".claude/commands/vietsub.md", "claude_command"),
    ("claude/skills/vietsub/SKILL.md", ".claude/skills/vietsub/SKILL.md", "claude_skill"),
    ("antigravity/skills/vietsub/SKILL.md", ".gemini/config/skills/vietsub/SKILL.md", "antigravity_skill"),
    ("codex/skills/vietsub/SKILL.md", ".codex/skills/vietsub/SKILL.md", "codex_skill"),
    ("cursor_windsurf/vietsub.mdc", ".cursor/rules/vietsub.mdc", "cursor_rule"),
)

BUNDLED_ASSET_DIRS: tuple[str, ...] = ("fonts", "glossaries", "examples", "adapters")


def resolve_vietsub_cli_path(kit_home: Path, is_windows: bool | None = None) -> Path:
    """Return the exact standalone venv CLI path inside kit_home so Agents never depend on system PATH."""
    win = (os.name == "nt") if is_windows is None else is_windows
    kit_root = kit_home.expanduser().resolve()
    if win:
        return kit_root / ".venv" / "Scripts" / "vietsub.exe"
    return kit_root / ".venv" / "bin" / "vietsub"


def format_cli_for_shell(cli_path: Path) -> str:
    """Format CLI path with forward slashes and safe quoting when spaces are present."""
    posix_path = cli_path.as_posix()
    if " " in posix_path:
        return f'"{posix_path}"'
    return posix_path


def render_adapter_template(raw_text: str, kit_home: Path, cli_path: Path) -> str:
    """Substitute exact CLI binary path and kit_home path into global adapter skill/command templates."""
    cli_cmd = format_cli_for_shell(cli_path)
    kit_home_posix = kit_home.expanduser().resolve().as_posix()

    rendered = raw_text
    for token in (
        "{{VIETSUB_BIN}}",
        "~/.vietsub-kit/.venv/Scripts/vietsub.exe",
        "~/.vietsub-kit/.venv/bin/vietsub",
        "~/.vietsub-kit/bin/vietsub.cmd",
        "~/.vietsub-kit/bin/vietsub",
    ):
        rendered = rendered.replace(token, cli_cmd)

    rendered = rendered.replace("{{VIETSUB_KIT_HOME}}", kit_home_posix)
    rendered = rendered.replace("~/.vietsub-kit", kit_home_posix)
    return rendered


def create_cli_wrappers(kit_home: Path) -> dict[str, str]:
    """Create ~/.vietsub-kit/bin/vietsub(.cmd) convenience wrappers pointing to ~/.vietsub-kit/.venv."""
    kit_root = kit_home.expanduser().resolve()
    bin_dir = kit_root / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)

    cmd_wrapper = bin_dir / "vietsub.cmd"
    cmd_wrapper.write_text(
        "@echo off\r\n"
        'set "VIETSUB_KIT_HOME=%~dp0.."\r\n'
        '"%~dp0..\\.venv\\Scripts\\vietsub.exe" %*\r\n',
        encoding="utf-8",
    )

    sh_wrapper = bin_dir / "vietsub"
    sh_wrapper.write_text(
        "#!/usr/bin/env sh\n"
        'KIT_HOME="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"\n'
        'export VIETSUB_KIT_HOME="${VIETSUB_KIT_HOME:-$KIT_HOME}"\n'
        'exec "$KIT_HOME/.venv/bin/vietsub" "$@"\n',
        encoding="utf-8",
        newline="\n",
    )
    try:
        current_mode = sh_wrapper.stat().st_mode
        sh_wrapper.chmod(current_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass

    return {
        "windows_wrapper": str(cmd_wrapper),
        "posix_wrapper": str(sh_wrapper),
    }


def sync_kit_bundle(source_root: Path, kit_home: Path) -> list[str]:
    """Copy bundled fonts/, glossaries/, examples/, and adapters/ into ~/.vietsub-kit/."""
    src_root = source_root.expanduser().resolve()
    dst_root = kit_home.expanduser().resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
    (dst_root / "workspaces").mkdir(parents=True, exist_ok=True)
    (dst_root / "user_glossaries").mkdir(parents=True, exist_ok=True)

    copied: list[str] = []
    if src_root == dst_root:
        return copied

    for folder_name in BUNDLED_ASSET_DIRS:
        src_dir = src_root / folder_name
        if not src_dir.exists():
            continue
        dst_dir = dst_root / folder_name
        shutil.copytree(src_dir, dst_dir, dirs_exist_ok=True)
        copied.append(str(dst_dir))
    return copied


def install_global_adapters(
    kit_home: Path,
    adapters_dir: Path,
    target_home: Path | None = None,
) -> dict[str, Any]:
    """Install global `/vietsub` skills, slash commands, and rules into local AI Agent config folders."""
    kit_root = kit_home.expanduser().resolve()
    adapters_root = adapters_dir.expanduser().resolve()
    home_root = (target_home or Path.home()).expanduser().resolve()

    if not adapters_root.exists():
        raise FileNotFoundError(
            f"Không tìm thấy thư mục bộ kết nối Agent tại: {adapters_root}"
        )

    cli_path = resolve_vietsub_cli_path(kit_root)
    installed: dict[str, str] = {}
    skipped: list[str] = []

    for rel_src, rel_dest, adapter_key in ADAPTER_TARGETS:
        src_file = adapters_root / rel_src
        if not src_file.exists():
            skipped.append(rel_src)
            continue

        raw_content = src_file.read_text(encoding="utf-8")
        rendered_content = render_adapter_template(raw_content, kit_root, cli_path)

        dest_file = home_root / rel_dest
        dest_file.parent.mkdir(parents=True, exist_ok=True)
        dest_file.write_text(rendered_content, encoding="utf-8")
        installed[adapter_key] = str(dest_file)

    return {
        "kit_home": str(kit_root),
        "target_home": str(home_root),
        "vietsub_bin": cli_path.as_posix(),
        "vietsub_cmd": format_cli_for_shell(cli_path),
        "installed": installed,
        "installed_files": list(installed.values()),
        "skipped_templates": skipped,
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m vietsub_kit.installer",
        description="Cài đặt bộ kỹ năng toàn cục /vietsub cho Claude Code, Antigravity, Codex và Cursor.",
    )
    parser.add_argument(
        "--kit-home",
        type=Path,
        default=Path(os.environ.get("VIETSUB_KIT_HOME") or (Path.home() / ".vietsub-kit")),
        help="Thư mục gốc cài đặt ~/.vietsub-kit",
    )
    parser.add_argument(
        "--adapters-dir",
        type=Path,
        default=None,
        help="Thư mục chứa các mẫu adapters/",
    )
    parser.add_argument(
        "--source-root",
        type=Path,
        default=None,
        help="Thư mục mã nguồn để đồng bộ fonts/, glossaries/, examples/, adapters/ vào kit_home",
    )
    parser.add_argument(
        "--target-home",
        type=Path,
        default=None,
        help="Thư mục HOME đích (mặc định là thư mục người dùng hiện tại)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Xuất kết quả dạng JSON",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    kit_home: Path = args.kit_home.expanduser().resolve()
    if args.source_root is not None:
        sync_kit_bundle(args.source_root, kit_home)

    create_cli_wrappers(kit_home)

    adapters_dir = args.adapters_dir
    if adapters_dir is None:
        candidate_in_kit = kit_home / "adapters"
        repo_candidate = Path(__file__).resolve().parents[2] / "adapters"
        adapters_dir = candidate_in_kit if candidate_in_kit.exists() else repo_candidate

    report = install_global_adapters(
        kit_home=kit_home,
        adapters_dir=adapters_dir,
        target_home=args.target_home,
    )

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("✅ Đã gắn thành công lệnh /vietsub toàn cục cho các AI Agent:")
        for key, dest in report["installed"].items():
            print(f"   • {key}: {dest}")
        print(f"   • Đường dẫn CLI cố định: {report['vietsub_bin']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
