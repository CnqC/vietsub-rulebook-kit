from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse


def parse_dragged_path(raw: str) -> Path:
    """Parse any path dragged & dropped into Windows PowerShell, CMD, macOS Terminal, VS Code, or file:/// URI."""
    if not raw or not raw.strip():
        raise ValueError("Đường dẫn file trống. Vui lòng kéo thả file PDF vào khung chat.")

    cleaned = raw.strip()

    # Handle PowerShell drag-and-drop prefix: & 'C:\path\file.pdf' or & "C:\path\file.pdf"
    if cleaned.startswith("&"):
        cleaned = cleaned[1:].strip()

    # Strip wrapping quotes or backticks
    if (cleaned.startswith('"') and cleaned.endswith('"')) or (
        cleaned.startswith("'") and cleaned.endswith("'")
    ) or (cleaned.startswith("`") and cleaned.endswith("`")):
        cleaned = cleaned[1:-1].strip()

    # Handle file:/// URI dragged from browser or IDE
    if cleaned.lower().startswith("file://"):
        parsed = urlparse(cleaned)
        uri_path = unquote(parsed.path)
        if os.name == "nt" and re.match(r"^/[A-Za-z]:", uri_path):
            uri_path = uri_path[1:]
        return Path(uri_path).expanduser()

    # Handle macOS/Linux backslash-escaped spaces when dragged into bash/zsh
    if os.name != "nt" and "\\ " in cleaned:
        cleaned = cleaned.replace("\\ ", " ")

    return Path(cleaned).expanduser()


def resolve_output_dir(input_pdf: Path, raw_out_dir: str | None = None) -> Path:
    """Resolve output directory; defaults to the same folder containing input_pdf."""
    if not raw_out_dir or raw_out_dir.strip().lower() in {"same", "default", "cung thu muc", "cùng thư mục", "."}:
        return input_pdf.resolve().parent
    out_path = parse_dragged_path(raw_out_dir)
    if out_path.suffix.lower() == ".pdf":
        return out_path.resolve().parent
    return out_path.resolve()


def pick_pdf_gui(timeout_sec: int = 30) -> Path | None:
    """Opt-in TopMost native file dialog with hard timeout so it never hangs silently behind an IDE."""
    script = (
        "import tkinter as tk\n"
        "from tkinter import filedialog\n"
        "root = tk.Tk()\n"
        "root.withdraw()\n"
        "try:\n"
        "    root.attributes('-topmost', True)\n"
        "except Exception:\n"
        "    pass\n"
        "p = filedialog.askopenfilename(\n"
        "    title='Chọn file PDF Rulebook cần dịch sang Tiếng Việt',\n"
        "    filetypes=[('PDF Files', '*.pdf'), ('All Files', '*.*')]\n"
        ")\n"
        "print(p or '')\n"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        selected = (proc.stdout or "").strip()
        if selected:
            return Path(selected)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return None


def pick_folder_gui(initial_dir: Path | None = None, timeout_sec: int = 30) -> Path | None:
    """Opt-in TopMost native folder picker with hard timeout."""
    init_str = str(initial_dir or Path.home()).replace("\\", "\\\\")
    script = (
        "import tkinter as tk\n"
        "from tkinter import filedialog\n"
        "root = tk.Tk()\n"
        "root.withdraw()\n"
        "try:\n"
        "    root.attributes('-topmost', True)\n"
        "except Exception:\n"
        "    pass\n"
        f"p = filedialog.askdirectory(title='Chọn thư mục lưu file PDF Tiếng Việt', initialdir='{init_str}')\n"
        "print(p or '')\n"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        selected = (proc.stdout or "").strip()
        if selected:
            return Path(selected)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return None
