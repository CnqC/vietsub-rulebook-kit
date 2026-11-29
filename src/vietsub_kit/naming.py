from __future__ import annotations

import re
from pathlib import Path

ILLEGAL_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
MULTI_SPACE_RE = re.compile(r"\s+")

KNOWN_DOC_TYPES = [
    ("Scenario Book", ("scenario", "campaign", "quest book", "adventure book", "playbook")),
    ("Appendix", ("appendix", "almanac", "card reference", "tile reference", "compendium", "birdpowers")),
    ("Glossary", ("glossary", "index", "lexicon")),
    ("FAQ", ("faq", "errata", "clarification")),
    ("Solo Rules", ("solo", "automa", "solitaire")),
    ("Player Aid", ("player aid", "quick reference", "summary sheet", "turn reference", "aid")),
    ("Expansion Rulebook", ("expansion", "extension", "promo", "module")),
    ("Rulebook", ("rulebook", "rules", "how to play", "game rules", "learn to play")),
]


def sanitize_filename_part(value: str, fallback: str) -> str:
    cleaned = ILLEGAL_FILENAME_CHARS.sub(" - ", value or "")
    cleaned = cleaned.replace("_", " ")
    cleaned = MULTI_SPACE_RE.sub(" ", cleaned).strip(" .-")
    return cleaned or fallback


def slugify_game_name(game_name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (game_name or "").lower()).strip("-")
    return slug or "unknown-game"


def build_output_filename(game_name: str, doc_type: str = "Rulebook", suffix_tag: str = "") -> str:
    """Format strictly as `<Tên game>_VietSub_<Loại tài liệu>.pdf`."""
    clean_game = sanitize_filename_part(game_name, "BoardGame")
    clean_type = sanitize_filename_part(doc_type, "Rulebook")
    if suffix_tag:
        clean_tag = ILLEGAL_FILENAME_CHARS.sub("-", suffix_tag).strip(" .-")
        if clean_tag:
            return f"{clean_game}_VietSub_{clean_type}_{clean_tag}.pdf"
    return f"{clean_game}_VietSub_{clean_type}.pdf"


def resolve_non_colliding_path(out_dir: Path, filename: str) -> Path:
    """Never overwrite an existing localized PDF; append _v2, _v3... if needed."""
    candidate = out_dir / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    ext = candidate.suffix or ".pdf"
    version = 2
    while True:
        next_candidate = out_dir / f"{stem}_v{version}{ext}"
        if not next_candidate.exists():
            return next_candidate
        version += 1


def infer_game_and_doctype(page1_texts: list[str], pdf_stem: str, page_count: int) -> tuple[str, str]:
    """Heuristically infer clean Game Title & Document Type from Page 1 text and filename."""
    combined_sample = " ".join([pdf_stem.replace("_", " "), *page1_texts[:15]]).lower()

    detected_type = "Rulebook"
    for doc_label, keywords in KNOWN_DOC_TYPES:
        if any(kw in combined_sample for kw in keywords):
            detected_type = doc_label
            break
    else:
        if page_count <= 2:
            detected_type = "Player Aid"

    # Infer game title: prefer clean prominent title line on page 1, else clean filename stem
    noise_patterns = re.compile(
        r"\b(rulebook|rules|eng|en|fr|de|jp|compressed|final|print|v\d+|r\d+|pdf)\b",
        re.IGNORECASE,
    )
    cleaned_stem = noise_patterns.sub(" ", pdf_stem.replace("_", " ").replace("-", " "))
    cleaned_stem = MULTI_SPACE_RE.sub(" ", cleaned_stem).strip(" ()-")

    for line in page1_texts[:6]:
        candidate = MULTI_SPACE_RE.sub(" ", line).strip()
        if 3 <= len(candidate) <= 48 and not candidate.lower().startswith(("designed by", "components", "setup")):
            # Handle spaced-out display titles like "W I N G S P A N"
            if re.fullmatch(r"(?:[A-Z]\s+){3,}[A-Z]", candidate):
                candidate = candidate.replace(" ", "").title()
            elif candidate.isupper() and len(candidate) > 4:
                candidate = candidate.title()
            if candidate.lower() not in {"rulebook", "rules", "overview", "introduction", "components"}:
                return (sanitize_filename_part(candidate, cleaned_stem or "BoardGame"), detected_type)

    title_fallback = cleaned_stem.title() if cleaned_stem.isupper() else (cleaned_stem or "BoardGame")
    return (sanitize_filename_part(title_fallback, "BoardGame"), detected_type)
