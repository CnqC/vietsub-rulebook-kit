from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from vietsub_kit.models import GlossaryDoc

ICON_TOKEN_RE = re.compile(r"\[ICON_[A-Za-z0-9_]+\]")
DOUBLE_BRACKET_RE = re.compile(r"\[\[[^\[\]\n]+\]\]")
SINGLE_BRACKET_RE = re.compile(r"\[[^\[\]\n]{1,40}\]")
NUMBER_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)?")

CRITICAL_RULE_RE = re.compile(
    r"\b(?:if|unless|except|must|may\s+not|cannot|instead|only)\b",
    re.IGNORECASE,
)

# Bidirectional equivalence groups between digits and common EN/FR/DE/VI number words
NUMBER_EQUIVALENCE_GROUPS: dict[str, tuple[str, ...]] = {
    "0": ("0", "zero", "zéro", "null", "không"),
    "1": ("1", "one", "un", "une", "ein", "eine", "einen", "einem", "một", "nhất", "đầu tiên", "đơn"),
    "2": ("2", "two", "deux", "zwei", "hai", "đôi", "cặp"),
    "3": ("3", "three", "trois", "drei", "ba"),
    "4": ("4", "four", "quatre", "vier", "bốn", "tư"),
    "5": ("5", "five", "cinq", "fünf", "năm", "lăm"),
    "6": ("6", "six", "sechs", "sáu"),
    "7": ("7", "seven", "sept", "sieben", "bảy"),
    "8": ("8", "eight", "huit", "acht", "tám"),
    "9": ("9", "nine", "neuf", "neun", "chín"),
    "10": ("10", "ten", "dix", "zehn", "mười", "chục"),
    "11": ("11", "eleven", "onze", "elf", "mười một"),
    "12": ("12", "twelve", "douze", "zwölf", "mười hai", "tá"),
}

WORD_TO_CANONICAL_DIGIT: dict[str, str] = {}
for _digit, _forms in NUMBER_EQUIVALENCE_GROUPS.items():
    for _f in _forms:
        WORD_TO_CANONICAL_DIGIT[_f] = _digit


def _load_unique_strings(tsv_path: Path) -> list[dict[str, Any]]:
    if not tsv_path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for raw_line in tsv_path.read_text(encoding="utf-8-sig").splitlines():
        if not raw_line.strip():
            continue
        parts = raw_line.split("\t")
        if len(parts) < 4:
            continue
        str_id = parts[0].strip()
        if str_id.lower() == "str_id":
            continue
        category = parts[1].strip()
        auto_locked = parts[2].strip().lower() in {"true", "1", "yes"}
        source_text = "\t".join(parts[3:]).replace("\\n", "\n")
        rows.append(
            {
                "str_id": str_id,
                "category": category,
                "auto_locked": auto_locked,
                "source_text": source_text,
            }
        )
    return rows


def _extract_bracket_tokens(text: str) -> tuple[Counter[str], Counter[str]]:
    """Return (icon_tokens_counter, non_icon_bracket_tokens_counter)."""
    icons = Counter(ICON_TOKEN_RE.findall(text))
    without_icons = ICON_TOKEN_RE.sub(" ", text)

    brackets: Counter[str] = Counter()
    for m in DOUBLE_BRACKET_RE.findall(without_icons):
        brackets[m] += 1
    without_double = DOUBLE_BRACKET_RE.sub(" ", without_icons)
    for m in SINGLE_BRACKET_RE.findall(without_double):
        brackets[m] += 1

    return icons, brackets


def _normalize_numeric_token(tok: str) -> set[str]:
    """Generate acceptable numeric representations (e.g. 1,000 <-> 1.000 <-> 1000, 2.5 <-> 2,5)."""
    variants = {tok}
    if "," in tok or "." in tok:
        variants.add(tok.replace(",", "."))
        variants.add(tok.replace(".", ","))
        # Thousands separator removal (e.g. 1,000 -> 1000)
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+", tok) or re.fullmatch(r"\d{1,3}(?:\.\d{3})+", tok):
            variants.add(tok.replace(",", "").replace(".", ""))
    if tok.isdigit():
        variants.add(str(int(tok)))
    return variants


def _target_has_number_equivalent(num_tok: str, tgt_without_icons: str, tgt_numbers: list[str]) -> bool:
    accepted_num_forms = _normalize_numeric_token(num_tok)
    for tn in tgt_numbers:
        if _normalize_numeric_token(tn) & accepted_num_forms:
            return True

    canonical = str(int(num_tok)) if num_tok.isdigit() else num_tok
    equiv_words = NUMBER_EQUIVALENCE_GROUPS.get(canonical, ())
    if equiv_words:
        tgt_low = tgt_without_icons.lower()
        for word in equiv_words:
            if word.isdigit():
                continue
            pattern = rf"(?<![\wÀ-ỹ]){re.escape(word)}(?![\wÀ-ỹ])"
            if re.search(pattern, tgt_low, flags=re.UNICODE):
                return True
    return False


def _whole_term_matches(term: str, text: str) -> list[str]:
    pattern = rf"(?<![A-Za-z0-9À-ỹ]){re.escape(term)}(?![A-Za-z0-9À-ỹ])"
    return re.findall(pattern, text, flags=re.IGNORECASE | re.UNICODE)


def verify_translations(ws_dir: Path, strict_mode: bool = False) -> dict[str, Any]:
    """Run deterministic 0-token QA checks across strings_unique.tsv and translations_map.json."""
    ws_dir = Path(ws_dir).resolve()
    unique_rows = _load_unique_strings(ws_dir / "strings_unique.tsv")

    translations_path = ws_dir / "translations_map.json"
    translations_map: dict[str, str] = {}
    if translations_path.exists():
        raw_map = json.loads(translations_path.read_text(encoding="utf-8"))
        if isinstance(raw_map, dict):
            translations_map = {str(k): str(v) for k, v in raw_map.items()}

    glossary: GlossaryDoc | None = None
    glossary_path = ws_dir / "03_Terminology_Glossary.json"
    if glossary_path.exists():
        try:
            glossary = GlossaryDoc.from_dict(json.loads(glossary_path.read_text(encoding="utf-8")))
        except Exception:
            glossary = None

    keep_original_terms = []
    component_label_terms = []
    if glossary is not None:
        keep_original_terms = [
            t for t in glossary.terms if t.policy == "KEEP_ORIGINAL" and t.source_term.strip()
        ]
        component_label_terms = [
            t for t in glossary.terms if t.policy == "COMPONENT_LABEL" and t.source_term.strip()
        ]

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    critical_rule_ids: list[str] = []

    for row in unique_rows:
        str_id = row["str_id"]
        src = row["source_text"]
        auto_locked = row["auto_locked"]

        if CRITICAL_RULE_RE.search(src):
            critical_rule_ids.append(str_id)

        target_vi = translations_map.get(str_id, "")
        if src.strip() and not target_vi.strip():
            errors.append(
                {
                    "str_id": str_id,
                    "code": "MISSING_TRANSLATION",
                    "message": f"Missing or empty Vietnamese translation for {str_id}.",
                    "source_text": src,
                    "target_vi": target_vi,
                }
            )
            continue

        # 1. [ICON_...] and bracket token ([egg], [[...]]) 1:1 check
        src_icons, src_brackets = _extract_bracket_tokens(src)
        tgt_icons, tgt_brackets = _extract_bracket_tokens(target_vi)

        if src_icons != tgt_icons:
            errors.append(
                {
                    "str_id": str_id,
                    "code": "ICON_TOKEN_MISMATCH",
                    "message": (
                        f"Inline icon tokens mismatch in {str_id}: expected {dict(src_icons)}, "
                        f"found {dict(tgt_icons)}."
                    ),
                    "source_text": src,
                    "target_vi": target_vi,
                }
            )

        for b_tok, req_cnt in src_brackets.items():
            if tgt_brackets.get(b_tok, 0) < req_cnt:
                errors.append(
                    {
                        "str_id": str_id,
                        "code": "BRACKET_TOKEN_MISMATCH",
                        "message": (
                            f"Bracket token {b_tok!r} not preserved 1:1 in {str_id} "
                            f"(expected {req_cnt}, found {tgt_brackets.get(b_tok, 0)})."
                        ),
                        "source_text": src,
                        "target_vi": target_vi,
                    }
                )

        # 2. Numeric token preservation (excluding [ICON_...] identifiers and bracket tags)
        src_no_icons = ICON_TOKEN_RE.sub(" ", src)
        tgt_no_icons = ICON_TOKEN_RE.sub(" ", target_vi)
        src_nums = NUMBER_TOKEN_RE.findall(src_no_icons)
        tgt_nums = NUMBER_TOKEN_RE.findall(tgt_no_icons)

        for num_tok in src_nums:
            if not _target_has_number_equivalent(num_tok, tgt_no_icons, tgt_nums):
                errors.append(
                    {
                        "str_id": str_id,
                        "code": "NUMBER_MISMATCH",
                        "message": f"Number token '{num_tok}' in {str_id} is missing from target_vi.",
                        "source_text": src,
                        "target_vi": target_vi,
                    }
                )

        # Also check source number words (one/two/three/four / un/deux / ein/zwei) if strict or numeric drop
        if not auto_locked:
            src_num_Counter = Counter(src_nums)
            for num_tok, cnt in src_num_Counter.items():
                if cnt >= 2 and _target_has_number_equivalent(num_tok, tgt_no_icons, tgt_nums):
                    # Count digit matches in target
                    norm_forms = _normalize_numeric_token(num_tok)
                    digit_hits = sum(1 for tn in tgt_nums if _normalize_numeric_token(tn) & norm_forms)
                    if digit_hits < cnt:
                        issue = {
                            "str_id": str_id,
                            "code": "REPEATED_NUMBER_COUNT_DIFF",
                            "message": (
                                f"Number '{num_tok}' appears {cnt} times in source_text of {str_id} "
                                f"but {digit_hits} digit time(s) in target_vi."
                            ),
                            "source_text": src,
                            "target_vi": target_vi,
                        }
                        if strict_mode:
                            errors.append(issue)
                        else:
                            warnings.append(issue)

        # 3. KEEP_ORIGINAL glossary term enforcement inside sentences & standalone strings
        for term in keep_original_terms:
            src_term = term.source_term.strip()
            src_hits = _whole_term_matches(src_term, src)
            if not src_hits:
                continue
            expected_verbatim = (term.target_vi or src_term).strip()
            tgt_hits = _whole_term_matches(expected_verbatim, target_vi)
            if len(tgt_hits) < len(src_hits):
                errors.append(
                    {
                        "str_id": str_id,
                        "code": "KEEP_ORIGINAL_VIOLATION",
                        "message": (
                            f"KEEP_ORIGINAL term '{expected_verbatim}' appeared {len(src_hits)} time(s) "
                            f"in {str_id} but only {len(tgt_hits)} time(s) in target_vi."
                        ),
                        "source_text": src,
                        "target_vi": target_vi,
                    }
                )

        # 4. COMPONENT_LABEL (Approach A) enforcement: printed English token/component name MUST remain visible
        for term in component_label_terms:
            src_term = term.source_term.strip()
            src_hits = _whole_term_matches(src_term, src)
            if not src_hits:
                continue
            tgt_hits = _whole_term_matches(src_term, target_vi)
            if len(tgt_hits) < len(src_hits):
                suggested = term.target_vi.strip() or (
                    f"{src_term} ({term.component_type.strip()})" if term.component_type.strip() else src_term
                )
                errors.append(
                    {
                        "str_id": str_id,
                        "code": "COMPONENT_LABEL_VIOLATION",
                        "message": (
                            f"COMPONENT_LABEL term '{src_term}' (expected form e.g. '{suggested}') "
                            f"appeared {len(src_hits)} time(s) in {str_id} but only {len(tgt_hits)} time(s) in target_vi."
                        ),
                        "source_text": src,
                        "target_vi": target_vi,
                    }
                )

    passed = (len(errors) == 0 and len(warnings) == 0) if strict_mode else (len(errors) == 0)
    context_profile_loaded = (ws_dir / "02_Game_Context_Profile.json").exists()

    report = {
        "passed": passed,
        "strict_mode": strict_mode,
        "context_profile_loaded": context_profile_loaded,
        "total_strings": len(unique_rows),
        "errors": errors,
        "warnings": warnings,
        "critical_rule_ids": critical_rule_ids,
    }
    (ws_dir / "05_Translation_QA_Report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {
        "passed": passed,
        "context_profile_loaded": context_profile_loaded,
        "total_strings": len(unique_rows),
        "errors": errors,
        "warnings": warnings,
        "critical_rule_ids": critical_rule_ids,
    }
