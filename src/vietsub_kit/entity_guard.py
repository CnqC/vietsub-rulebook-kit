from __future__ import annotations

import re

from vietsub_kit.models import GlossaryDoc

ICON_TOKEN_RE = re.compile(r"\[ICON_[A-Za-z0-9_]+\]")
SINGLE_MARKER_RE = re.compile(r"^[\(\[\{]?\d*[A-Za-z]\d*[\)\]\}\.:]?$")
DICE_OR_ROMAN_RE = re.compile(
    r"^[\(\[]?(?:\d+[xX×]|[xX×]\d+|\d*[dD]\d+|(?:II|III|IV|VI|VII|VIII|IX|XI|XII))[\)\]\.:]?$"
)


def classify_auto_locked_string(
    text: str,
    category: str,
    glossary: GlossaryDoc | None,
) -> tuple[bool, str, str]:
    """Deterministically classify strings requiring 0 LLM tokens that must stay locked verbatim.

    Returns (is_locked, locked_translation, reason_code).
    """
    stripped = (text or "").strip()
    if not stripped:
        return (True, text, "NUMBER_OR_SYMBOL")

    # 1. Pure [ICON_...] tokens (including multiple icons separated only by spaces/punctuation)
    if ICON_TOKEN_RE.search(stripped):
        remainder = ICON_TOKEN_RE.sub("", stripped).strip()
        if not remainder or re.fullmatch(r"[\s/,:;()+\-–—×*•]+", remainder):
            return (True, text, "ICON_ONLY")

    # 2. Pure numbers / dice / math / punctuation / single-letter callouts ("1", "2-4", "+3", "10%", "(A)")
    if not any(ch.isalpha() for ch in stripped):
        return (True, text, "NUMBER_OR_SYMBOL")
    if SINGLE_MARKER_RE.fullmatch(stripped) or DICE_OR_ROMAN_RE.fullmatch(stripped):
        return (True, text, "NUMBER_OR_SYMBOL")

    # 3. Physical card lock for CARD_NAME or PROPER_NOUN_INDEX
    norm_category = (category or "").strip().upper()
    if norm_category in {"CARD_NAME", "PROPER_NOUN_INDEX"}:
        if glossary is None or glossary.physical_card_lock:
            return (True, text, "PHYSICAL_CARD_LOCK")

    # 4. Exact case-insensitive match against KEEP_ORIGINAL or COMPONENT_LABEL (Approach A)
    if glossary is not None:
        folded = stripped.casefold()
        for term in glossary.terms:
            if term.source_term.strip().casefold() != folded:
                continue
            if term.policy == "KEEP_ORIGINAL":
                return (True, term.target_vi or text, "GLOSSARY_KEEP_ORIGINAL")
            if term.policy == "COMPONENT_LABEL":
                label_val = term.target_vi.strip()
                if not label_val:
                    ctype = term.component_type.strip()
                    label_val = f"{term.source_term.strip()} ({ctype})" if ctype else term.source_term.strip()
                return (True, label_val, "GLOSSARY_COMPONENT_LABEL")

    return (False, "", "")
