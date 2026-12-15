"""Page-level evidence resolution and numeric provenance checks."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any


def norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _canonical_quote(text: Any) -> str:
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = s.replace("\u00ad", "").replace("\u200b", "")
    s = s.translate(str.maketrans({
        "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
        "\u2013": "-", "\u2014": "-", "\u2212": "-",
    }))
    s = re.sub(r"([A-Za-z])-\s+([A-Za-z])", r"\1\2", s)
    return re.sub(r"\s+", " ", s).strip()


def _source_entry(reference: Any, sources: list[dict[str, Any]]) -> dict[str, Any] | None:
    if isinstance(reference, dict):
        reference = reference.get("source") or reference.get("path") or reference.get("file")
    value = str(reference or "")
    folded = value.casefold()
    for source in sources:
        if folded and folded in (source.get("id", "").casefold(), source.get("path", "").casefold(), source.get("name", "").casefold(), Path(source.get("extracted_text", "")).name.casefold()):
            return source
    for source in sources:
        if folded and (folded in source.get("path", "").casefold() or Path(source.get("path", "")).stem.casefold() == folded):
            return source
    return None


def _pages(source: dict[str, Any]) -> dict[int, str]:
    try:
        marked = Path(source["extracted_text"]).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return {}
    chunks = re.split(r"^=== PAGE (\d+) ===\s*$", marked, flags=re.MULTILINE)
    result = {}
    for index in range(1, len(chunks) - 1, 2):
        result[int(chunks[index])] = chunks[index + 1]
    return result


def _number_tokens(text: str) -> list[str]:
    # Exclude identifiers such as COVID19 or 3D, while retaining exact decimal,
    # percentage, scientific-notation and thousands-separated source values.
    normalized = re.sub(r"(\d)\s+%", r"\1%", str(text or ""))
    pattern = r"(?<![A-Za-z0-9_])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?%?"
    return re.findall(pattern, normalized)


def _canonical_number(token: str) -> str:
    return token.replace(",", "").replace("+", "").casefold()


def _numeric_key(token: str) -> tuple[bool, float] | None:
    c = _canonical_number(token)
    is_pct = c.endswith("%")
    num_str = c[:-1] if is_pct else c
    try:
        return (is_pct, float(num_str))
    except ValueError:
        return None


def _strip_notes_meta_numbers(notes: str) -> str:
    """Remove purely structural slide-order / talk-timing meta-numbers from speaker notes."""
    s = str(notes or "")
    patterns = [
        r"(?i)\b(?:slide|slides|page|pages|p\.?|sec\.?|section)\s*\d+(?:\s*[-–]\s*\d+)?\b",
        r"(?i)\b\d+(?:\.\d+)?\s*(?:seconds?|secs?|minutes?|mins?)\b",
        r"第\s*\d+\s*(?:页|张|部分|节)",
        r"\d+(?:\.\d+)?\s*(?:秒|分钟)",
    ]
    for pat in patterns:
        s = re.sub(pat, " ", s)
    return s


def _numeric_provenance(text: str, quotes: list[str]) -> dict[str, Any]:
    haystack = [_canonical_number(token) for quote in quotes for token in _number_tokens(quote)]
    haystack_keys = {k for quote in quotes for token in _number_tokens(quote) for k in (_numeric_key(token),) if k is not None}
    missing = []
    for token in _number_tokens(text):
        canonical = _canonical_number(token)
        if canonical in haystack:
            continue
        key = _numeric_key(token)
        if key is not None and key in haystack_keys:
            continue
        if canonical not in missing:
            missing.append(canonical)
    return {"result": "pass" if not missing else "fail", "missing_numbers": missing}


def verify_page_evidence(document: dict[str, Any], source_index: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    sources = source_index.get("sources", [])
    cache: dict[str, dict[int, str]] = {}
    flattened: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    for slide_number, page in enumerate(document.get("pages", []), 1):
        evidence = page.get("evidence", [])
        page_quotes = []
        page_failures = []
        if not evidence:
            page_failures.append("no page-level evidence")
            checks.append({"check": "slide %d evidence present" % slide_number, "result": "fail", "detail": "Add at least one exact source quote and locator"})
        for item_number, item in enumerate(evidence, 1):
            record = dict(item) if isinstance(item, dict) else {"quote": str(item)}
            record.update({"slide": slide_number, "page_id": page.get("id"), "claim": page.get("claim", page.get("title", ""))})
            source = _source_entry(record.get("source"), sources)
            quote = norm(record.get("quote"))
            if not quote:
                record["match"] = False
                page_failures.append("evidence %d has no quote" % item_number)
            elif source is None:
                record["match"] = False
                page_failures.append("evidence %d source not found" % item_number)
            else:
                record["source_id"] = source["id"]
                record["source"] = source["path"]
                if source["id"] not in cache:
                    cache[source["id"]] = _pages(source)
                source_pages = cache[source["id"]]
                locator = record.get("page", record.get("slide", record.get("row", record.get("field"))))
                if locator is None:
                    record["match"] = False
                    page_failures.append("evidence %d lacks page/slide/row/field" % item_number)
                else:
                    try:
                        page_number = int(record.get("page", record.get("slide", 1)))
                    except (TypeError, ValueError):
                        page_number = -1
                    haystack = norm(source_pages.get(page_number, "")) if source_pages else ""
                    if record.get("row") is not None and page_number in source_pages:
                        lines = source_pages[page_number].splitlines()
                        try:
                            haystack = norm(lines[int(record["row"]) - 1])
                        except (ValueError, TypeError, IndexError):
                            haystack = ""
                    strict_match = bool(haystack and quote in haystack)
                    if not strict_match and haystack:
                        cq, ch = _canonical_quote(quote), _canonical_quote(haystack)
                        record["match"] = bool(cq and cq in ch)
                        if record["match"]:
                            record["match_mode"] = "canonical_pdf_normalized"
                    else:
                        record["match"] = strict_match
                    if not record["match"]:
                        page_failures.append("evidence %d quote/locator mismatch" % item_number)
                    if record["match"]:
                        page_quotes.append(quote)
            flattened.append(record)
        scientific_text = "\n".join([
            str(page.get("title", "")), str(page.get("claim", "")),
            str(page.get("subtitle", "")), *page.get("body", []),
            _strip_notes_meta_numbers(str(page.get("notes", ""))),
        ])
        numeric = _numeric_provenance(scientific_text, page_quotes)
        if numeric["result"] == "fail":
            page_failures.append("numbers absent from page evidence: " + ", ".join(numeric["missing_numbers"]))
        checks.append({"check": "slide %d numeric provenance" % slide_number, "result": numeric["result"], "detail": numeric["missing_numbers"] or "Every numeric token occurs in a matched page quote"})
        checks.append({"check": "slide %d evidence quotes" % slide_number, "result": "fail" if page_failures else "pass", "detail": page_failures or "All quotes match the cited extracted page after whitespace normalization"})
    return flattened, checks
