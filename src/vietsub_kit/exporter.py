from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pymupdf as fitz

from vietsub_kit.models import JobState
from vietsub_kit.naming import resolve_non_colliding_path
from vietsub_kit.workspace import save_job_state

LARGE_IMAGE_PIXEL_THRESHOLD = 250_000


def _optimize_pdf_rasters_and_fonts(doc: fitz.Document, jpeg_quality: int = 88) -> None:
    """Compress large non-alpha Flate/raw raster XObjects to JPEG when smaller, then subset fonts."""
    quality = max(50, min(98, int(jpeg_quality)))
    seen_xrefs: set[int] = set()

    for page in doc:
        for img_info in page.get_images(full=True):
            xref = int(img_info[0])
            smask = int(img_info[1])
            width = int(img_info[2])
            height = int(img_info[3])
            bpc = int(img_info[4])

            if xref in seen_xrefs:
                continue
            seen_xrefs.add(xref)

            if smask != 0 or bpc < 8 or (width * height) <= LARGE_IMAGE_PIXEL_THRESHOLD:
                continue

            try:
                _, filter_val = doc.xref_get_key(xref, "Filter")
                if "DCTDecode" in filter_val or "JPXDecode" in filter_val:
                    continue

                raw_stream = doc.xref_stream_raw(xref)
                orig_len = len(raw_stream)
                if orig_len == 0:
                    continue

                pix = fitz.Pixmap(doc, xref)
                if pix.alpha:
                    continue
                if pix.n not in (1, 3):
                    pix = fitz.Pixmap(fitz.csRGB, pix)

                jpg_bytes = pix.tobytes("jpeg", jpg_quality=quality)
                if len(jpg_bytes) < int(orig_len * 0.92):
                    page.replace_image(xref, stream=jpg_bytes)
            except Exception:
                # Never break PDF export if an exotic publisher XObject cannot be transcoded
                continue

    try:
        doc.subset_fonts()
    except Exception:
        pass


def export_final_pdf(
    ws_dir: Path,
    target_path: Path,
    jpeg_quality: int = 88,
    fallback_root: Path | None = None,
) -> dict[str, Any]:
    """Optimize localized_draft.pdf and write to target_path with Sandbox Safe-Save Shield."""
    ws_dir = Path(ws_dir)
    target_path = Path(target_path)

    draft_path = ws_dir / "localized_draft.pdf"
    if not draft_path.exists():
        raise FileNotFoundError(f"Localized draft PDF not found at: {draft_path}")

    doc = fitz.open(draft_path)
    try:
        page_count = len(doc)
        _optimize_pdf_rasters_and_fonts(doc, jpeg_quality=jpeg_quality)
        pdf_bytes = doc.tobytes(garbage=4, deflate=True)
    finally:
        doc.close()

    used_sandbox_fallback = False
    final_path = target_path

    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(pdf_bytes)
    except (PermissionError, OSError):
        base_fallback = Path(fallback_root) if fallback_root is not None else Path.cwd()
        safe_dir = base_fallback / "VietSub_Output"
        safe_dir.mkdir(parents=True, exist_ok=True)
        final_path = resolve_non_colliding_path(safe_dir, target_path.name)
        final_path.write_bytes(pdf_bytes)
        used_sandbox_fallback = True

    state_file = ws_dir / "progress.json"
    if state_file.exists():
        state = JobState.from_dict(json.loads(state_file.read_text(encoding="utf-8")))
    else:
        state = JobState(
            job_id=ws_dir.name,
            input_pdf=str(draft_path),
            output_dir=str(final_path.parent),
            total_pages=page_count,
        )
    state.exported_pdf_path = str(final_path)
    save_job_state(ws_dir, state)

    return {
        "output_path": str(final_path),
        "used_sandbox_fallback": used_sandbox_fallback,
        "file_size_bytes": int(final_path.stat().st_size),
        "page_count": page_count,
    }
