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


def _matches_any_keyword(text: str, keywords: tuple[str, ...]) -> bool:
    for kw in keywords:
        if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", text, re.IGNORECASE):
            return True
    return False


_CALLOUT_OR_URL_RE = re.compile(
    r"(?:https?://|www\.|\.[a-z]{2,4}\b|^\s*(?:stop|note|warning|important|caution|read\s+this|if\s+you|how\s+to|and\s+watch|designed\s+by|illustrated\s+by|components|setup|contents|table\s+of\s+contents|credits)\b)",
    re.IGNORECASE,
)
_GENERIC_HEADERS = {
    "rulebook",
    "rules",
    "overview",
    "introduction",
    "components",
    "appendix",
    "glossary",
    "index",
    "player aid",
    "reference",
    "stop",
    "warning",
    "note",
    "notes",
    "credits",
    "contents",
}


def infer_game_and_doctype(page1_texts: list[str], pdf_stem: str, page_count: int) -> tuple[str, str]:
    """Heuristically infer clean Game Title & Document Type from Page 1 text and filename."""
    stem_normalized = pdf_stem.replace("_", " ").replace("-", " ")
    page1_sample = " ".join(page1_texts[:15])
    combined_sample = f"{stem_normalized} {page1_sample}"

    detected_type = "Rulebook"
    for doc_label, keywords in KNOWN_DOC_TYPES:
        if _matches_any_keyword(combined_sample, keywords):
            detected_type = doc_label
            break
    else:
        if page_count <= 2:
            detected_type = "Player Aid"

    # Clean filename stem: strip doc-type/version tokens & standalone (YYYY) edition years
    noise_patterns = re.compile(
        r"\(\s*(?:19|20)\d{2}\s*\)|\b(rulebook|rules|appendix|glossary|player\s+aid|eng|en|fr|de|jp|compressed|final|print|v\d+|r\d+|pdf)\b",
        re.IGNORECASE,
    )
    cleaned_stem = noise_patterns.sub(" ", stem_normalized)
    cleaned_stem = MULTI_SPACE_RE.sub(" ", cleaned_stem).strip(" ()-")

    for line in page1_texts[:6]:
        candidate = MULTI_SPACE_RE.sub(" ", line).strip()
        if not (3 <= len(candidate) <= 48):
            continue
        # Reject callout sentences, punctuation-ended blurbs, URLs, and generic section titles
        if candidate[-1] in "!?.:;," or _CALLOUT_OR_URL_RE.search(candidate):
            continue
        # Handle spaced-out display titles like "W I N G S P A N" before word-count checks
        if re.fullmatch(r"(?:[A-Z]\s+){3,}[A-Z]", candidate):
            candidate = candidate.replace(" ", "").title()
        elif candidate.isupper() and len(candidate) > 4:
            candidate = candidate.title()
        if len(candidate.split()) > 6:
            continue
        # Reject lowercase prose fragments (e.g. "and watch a video")
        alpha_words = [w.strip("()'\"“”") for w in candidate.split() if any(ch.isalpha() for ch in w)]
        if alpha_words and not alpha_words[0][0].isupper():
            continue
        # Reject cover taglines/subtitles when the filename stem contains the fuller game title
        if cleaned_stem and len(cleaned_stem) > len(candidate) + 2:
            if cleaned_stem.lower().endswith(candidate.lower()) or re.fullmatch(
                r"an?\s+.+\bgame\b", candidate, re.IGNORECASE
            ):
                continue
        if candidate.lower() not in _GENERIC_HEADERS:
            return (sanitize_filename_part(candidate, cleaned_stem or "BoardGame"), detected_type)

    title_fallback = cleaned_stem.title() if cleaned_stem.isupper() else (cleaned_stem or "BoardGame")
    return (sanitize_filename_part(title_fallback, "BoardGame"), detected_type)
