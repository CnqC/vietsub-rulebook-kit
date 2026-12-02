from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

from vietsub_kit.models import GlossaryDoc, JobState
from vietsub_kit.naming import slugify_game_name


def get_kit_home() -> Path:
    """Return ~/.vietsub-kit (or VIETSUB_KIT_HOME override for testing)."""
    override = os.environ.get("VIETSUB_KIT_HOME")
    base = Path(override).expanduser() if override else (Path.home() / ".vietsub-kit")
    (base / "workspaces").mkdir(parents=True, exist_ok=True)
    (base / "user_glossaries").mkdir(parents=True, exist_ok=True)
    return base


def get_bundled_root() -> Path:
    """Locate bundled repo root containing fonts/ and glossaries/."""
    env_root = os.environ.get("VIETSUB_KIT_ROOT")
    if env_root and Path(env_root).exists():
        return Path(env_root)
    # Walk up from src/vietsub_kit/workspace.py -> repo root
    pkg_root = Path(__file__).resolve().parents[2]
    if (pkg_root / "fonts").exists():
        return pkg_root
    home_root = get_kit_home()
    if (home_root / "fonts").exists():
        return home_root
    default_home = Path.home() / ".vietsub-kit"
    if (default_home / "fonts").exists():
        return default_home
    return home_root


def compute_pdf_job_id(input_pdf: Path) -> str:
    """Deterministic job_id from file content hash so /vietsub resume finds the exact workspace."""
    hasher = hashlib.sha256()
    with input_pdf.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 256)
            if not chunk:
                break
            hasher.update(chunk)
    short_hash = hasher.hexdigest()[:10]
    slug = slugify_game_name(input_pdf.stem)[:28]
    return f"{slug}_{short_hash}"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def create_or_load_workspace(input_pdf: Path, out_dir: Path) -> tuple[Path, JobState]:
    kit_home = get_kit_home()
    job_id = compute_pdf_job_id(input_pdf)
    ws_dir = kit_home / "workspaces" / job_id
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "batches").mkdir(exist_ok=True)
    (ws_dir / "assets").mkdir(exist_ok=True)
    (ws_dir / "comparisons").mkdir(exist_ok=True)

    state_file = ws_dir / "progress.json"
    if state_file.exists():
        state = JobState.from_dict(json.loads(state_file.read_text(encoding="utf-8")))
        state.output_dir = str(out_dir)
        save_job_state(ws_dir, state)
        return ws_dir, state

    state = JobState(
        job_id=job_id,
        input_pdf=str(input_pdf.resolve()),
        output_dir=str(out_dir.resolve()),
        updated_at=now_iso(),
    )
    save_job_state(ws_dir, state)
    _write_latest_pointer(kit_home, ws_dir)
    return ws_dir, state


def save_job_state(ws_dir: Path, state: JobState) -> None:
    state.updated_at = now_iso()
    state_file = ws_dir / "progress.json"
    state_file.write_text(json.dumps(state.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    _write_latest_pointer(get_kit_home(), ws_dir)


def load_latest_workspace() -> tuple[Path, JobState] | None:
    pointer = get_kit_home() / "latest_workspace.txt"
    if not pointer.exists():
        return None
    ws_dir = Path(pointer.read_text(encoding="utf-8").strip())
    state_file = ws_dir / "progress.json"
    if not state_file.exists():
        return None
    return ws_dir, JobState.from_dict(json.loads(state_file.read_text(encoding="utf-8")))


def _write_latest_pointer(kit_home: Path, ws_dir: Path) -> None:
    (kit_home / "latest_workspace.txt").write_text(str(ws_dir.resolve()), encoding="utf-8")


def save_user_glossary(glossary: GlossaryDoc) -> Path:
    """Persist approved game glossary so future expansions/appendices inherit 100% of terms."""
    slug = slugify_game_name(glossary.game_slug or glossary.game_title)
    dest = get_kit_home() / "user_glossaries" / f"{slug}.json"
    dest.write_text(json.dumps(glossary.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return dest


def load_matching_glossary(game_name: str, bundled_dir: Path | None = None) -> GlossaryDoc | None:
    """Search user_glossaries first, then bundled community glossaries by fuzzy game family match."""
    query_slug = slugify_game_name(game_name)
    search_dirs = [get_kit_home() / "user_glossaries"]
    root_glossaries = bundled_dir or (get_bundled_root() / "glossaries")
    if root_glossaries.exists():
        search_dirs.append(root_glossaries)

    for folder in search_dirs:
        if not folder.exists():
            continue
        for json_file in sorted(folder.glob("*.json")):
            file_slug = json_file.stem.lower()
            if file_slug in query_slug or query_slug in file_slug:
                data = json.loads(json_file.read_text(encoding="utf-8"))
                return GlossaryDoc.from_dict(data)
    return None


def cleanup_stale_workspaces(max_age_days: int = 14) -> int:
    """Clean completed temporary workspaces older than max_age_days while preserving user_glossaries."""
    ws_root = get_kit_home() / "workspaces"
    if not ws_root.exists():
        return 0
    cutoff = time.time() - (max_age_days * 86400)
    removed = 0
    for child in ws_root.iterdir():
        if not child.is_dir():
            continue
        state_file = child / "progress.json"
        if state_file.exists() and state_file.stat().st_mtime < cutoff:
            try:
                data = json.loads(state_file.read_text(encoding="utf-8"))
                if data.get("exported_pdf_path"):
                    shutil.rmtree(child, ignore_errors=True)
                    removed += 1
            except Exception:
                continue
    return removed
