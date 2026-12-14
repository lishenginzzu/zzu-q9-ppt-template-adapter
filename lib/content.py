"""Conservative source-only fallback outline and page-model helpers."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

from .ooxml import inspect_deck


ROLE_SEQUENCE = ["question", "background", "method", "result", "result", "discussion", "limitation", "conclusion"]
ROLE_KEYWORDS = {
    "question": ("research question", "objective", "aim", "hypothesis", "problem", "asks whether", "we investigate", "this study", "研究问题", "研究目的", "目标", "假设"),
    "background": ("background", "introduction", "previous", "prior work", "prior", "背景", "引言", "已有研究"),
    "method": ("method", "materials", "experiment", "procedure", "dataset", "model", "comparison", "compared", "analysis", "analyzed", "collected", "measured", "reviewers", "simulation", "calculated", "implemented", "方法", "材料", "实验", "数据", "比较", "测量", "分析"),
    "result": ("result", "we found", "showed", "observed", "outperform", "accuracy", "reduced", "increased", "decreased", "improved", "achieved", "yielded", "median", "performance", "outcome", "significant", "结果", "发现", "表明", "提高", "下降", "上升", "提升", "达到", "显著"),
    "discussion": ("discussion", "interpret", "suggest", "implication", "讨论", "解释", "提示"),
    "limitation": ("limitation", "limited", "however", "future work", "caveat", "cannot", "does not", "not reported", "not clinical", "局限", "限制", "未来工作", "但", "无法", "不能", "未报告"),
    "conclusion": ("conclusion", "in summary", "overall", "demonstrate", "the results support", "we conclude", "结论", "总结", "总之"),
}
ROLE_TITLES = {
    "question": "Research question and objective", "background": "Background and evidence scope",
    "method": "Methods and study design", "result": "Results: source-reported findings",
    "discussion": "Interpretation within the reported evidence", "limitation": "Limitations and uncertainty",
    "conclusion": "Conclusion bounded by the source",
}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _sentences(page_text: str) -> list[str]:
    lines = []
    for raw in page_text.splitlines():
        line = _norm(raw)
        if not line or line.startswith(("===", "#")) or len(line) < 25 or len(line) > 700:
            continue
        if re.match(r"^(references|acknowledg|appendix|参考文献|致谢)", line, re.IGNORECASE):
            continue
        pieces = re.split(r"(?<=[.!?。！？])\s+(?=[A-Z0-9(（\[一-龥])", line)
        for piece in pieces:
            clean = _norm(piece)
            if 25 <= len(clean) <= 420 and len(clean.split()) >= 4:
                lines.append(clean)
    return lines


def _evidence(source: dict[str, Any], page: int, quote: str) -> dict[str, Any]:
    item = {"source": source["path"], "page": page, "quote": quote}
    caption = next((value for value in source.get("captions", []) if value and value in quote), None)
    if caption:
        item["caption"] = caption
    return item


def _collect_candidates(source_index: dict[str, Any]) -> list[dict[str, Any]]:
    candidates = []
    for source in source_index.get("sources", []):
        if source.get("status") == "failed" or source.get("name") == "task.md":
            continue
        try:
            marked = Path(source["extracted_text"]).read_text(encoding="utf-8")
        except OSError:
            continue
        chunks = re.split(r"^=== PAGE (\d+) ===\s*$", marked, flags=re.MULTILINE)
        for index in range(1, len(chunks) - 1, 2):
            page_number = int(chunks[index])
            for sentence in _sentences(chunks[index + 1]):
                candidates.append({"source": source, "page": page_number, "quote": sentence})
    return candidates


_STOPWORDS = set("about above after again against along among and are because been before being below between both but can could did does doing down during each few for from further had has have having her here hers him his how into its itself just more most not now off once only other our out over own same she should some such than that the their them then there these they this those through too under until very was were what when where which while who whom why will with you your study studies results result research method methods using used use".split())
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])[-+±]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?%?")
_LABEL_RE = re.compile(r"(?i)\b(?:fig(?:ure)?s?\.?|tables?)\s*S?\d+(?:[.:-]\d+)*[A-Z]?|(?:图|表)\s*S?\d+(?:[.:-]\d+)*[A-Z]?")


def _features(text: str) -> set[str]:
    lowered = text.casefold()
    words = {word for word in re.findall(r"[a-z][a-z-]{3,}", lowered) if word not in _STOPWORDS}
    for sequence in re.findall(r"[\u3400-\u9fff]{2,}", text):
        words.update(sequence[index:index + 2] for index in range(len(sequence) - 1))
    return words


def _prepare_paper_index(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    prepared = [dict(candidate, features=_features(candidate["quote"])) for candidate in candidates]
    frequency = Counter(feature for candidate in prepared for feature in candidate["features"])
    total = max(1, len(prepared))
    for candidate in prepared:
        candidate["weights"] = {feature: 1.0 + __import__("math").log((total + 1) / (frequency[feature] + 1))
                                for feature in candidate["features"]}
    return prepared


def _paper_links(prepared: list[dict[str, Any]], text: str, limit: int = 3) -> list[dict[str, Any]]:
    features = _features(text)
    numbers = set(_NUMBER_RE.findall(text))
    labels = {_norm(value).casefold() for value in _LABEL_RE.findall(text)}
    normalized_text = _norm(text).casefold()
    scored = []
    for position, candidate in enumerate(prepared):
        quote = candidate["quote"]
        shared = features & candidate["features"]
        lexical = sum(candidate["weights"][feature] for feature in shared)
        matched_numbers = numbers & set(_NUMBER_RE.findall(quote))
        quote_labels = {_norm(value).casefold() for value in _LABEL_RE.findall(quote)}
        matched_labels = labels & quote_labels
        normalized_quote = _norm(quote).casefold()
        exact = ((len(normalized_quote) >= 25 and normalized_quote in normalized_text) or
                 (len(normalized_text) >= 25 and normalized_text in normalized_quote))
        score = lexical + 6 * len(matched_numbers) + 12 * len(matched_labels) + (25 if exact else 0)
        # Numeric/label-only matches are useful, but require some context unless the source text is exact.
        if not exact and not matched_labels and lexical < 4.0:
            continue
        if score < 5.0:
            continue
        scored.append((-score, position, candidate, sorted(matched_numbers), sorted(matched_labels), exact))
    scored.sort(key=lambda row: (row[0], row[1]))
    selected = []
    seen = set()
    for negative, _, candidate, matched_numbers, matched_labels, exact in scored:
        key = (candidate["source"]["path"], candidate["page"], candidate["quote"])
        if key in seen:
            continue
        seen.add(key)
        selected.append(dict(_evidence(candidate["source"], candidate["page"], candidate["quote"]),
                             match_method="exact-source-text" if exact else "auditable lexical/numeric/figure-label retrieval",
                             relevance_score=round(-negative, 3), matched_numbers=matched_numbers,
                             matched_labels=matched_labels,
                             verification_note="Quote and locator are exact; contextual equivalence must be reviewed by the Agent."))
        if len(selected) >= limit:
            break
    return selected


def _visual_suggestions(source_index: dict[str, Any], text: str, paper_links: list[dict[str, Any]]) -> list[dict[str, Any]]:
    labels = {_norm(value).casefold() for value in _LABEL_RE.findall(text)}
    linked_pages = {(item["source"], item.get("page")) for item in paper_links}
    terms = _features(text)
    ranked = []
    for source in source_index.get("sources", []):
        if source.get("suffix") == ".pptx":
            continue
        for candidate in source.get("visual_candidates", []):
            caption = candidate.get("caption", "")
            caption_labels = {_norm(value).casefold() for value in _LABEL_RE.findall(caption)}
            label_match = labels & caption_labels
            shared = terms & _features(caption)
            score = 20 * len(label_match) + len(shared)
            if (candidate.get("source"), candidate.get("page")) in linked_pages:
                score += 2
            if score >= 3:
                ranked.append(dict(candidate, match_score=score, matched_labels=sorted(label_match),
                                   status="suggestion only; inspect the source page and caption before assigning a bbox"))
    ranked.sort(key=lambda item: (-item["match_score"], item.get("source", ""), item.get("page", 0)))
    return ranked[:3]


def _pick(candidates: list[dict[str, Any]], role: str, used: set[str], count: int = 2) -> list[dict[str, Any]]:
    keywords = ROLE_KEYWORDS.get(role, ())
    scored = []
    for position, candidate in enumerate(candidates):
        quote = candidate["quote"]
        if quote in used:
            continue
        lowered = quote.casefold()
        score = 0
        for word in keywords:
            lowered_word = word.casefold()
            if re.fullmatch(r"[a-z]+", lowered_word):
                matched = re.search(r"\b" + re.escape(lowered_word) + r"s?\b", lowered) is not None
            else:
                matched = lowered_word in lowered
            if matched:
                score += 3
        if role == "result" and re.search(r"\d", quote) and score:
            score += 2
        if role == "limitation" and not score:
            continue
        if score and 45 <= len(quote) <= 280:
            score += 1
        scored.append((-score, position, candidate))
    scored.sort(key=lambda row: (row[0], row[1]))
    positive = [row for row in scored if row[0] < 0]
    pool = positive or scored
    selected = []
    for negative_score, _, candidate in pool:
        selected.append(candidate)
        used.add(candidate["quote"])
        if len(selected) >= count:
            break
    return selected


def infer_operations(task_text: str) -> list[dict[str, str]]:
    operations = []
    rules = [
        ("compress", r"compress|reduce|shorten|压缩|精简|压到|减少"),
        ("expand", r"expand|elaborate|add detail|扩写|扩展|增加细节"),
        ("retarget", r"audience|reviewer|panel|advisor|peer|听众|受众|评审|导师|同行"),
        ("translate", r"translate|in English|in Chinese| bilingual|翻译|英文|中文|双语"),
        ("reorder", r"reorder|move .*slide|page order|重排|调整.*顺序|移动.*页"),
        ("adapt_template", r"template|master|layout|模板|母版|版式"),
    ]
    for operation, pattern in rules:
        match = re.search(pattern, task_text, re.IGNORECASE)
        if match:
            operations.append({"op": operation, "instruction": match.group(0), "reason": "Explicit task language; Agent must implement it in pages.json before rendering"})
    return operations


def _allocate_seconds(count: int, total: int | None) -> list[int]:
    if not total or count <= 0:
        return [0] * count
    base, remainder = divmod(int(total), count)
    return [base + (1 if index < remainder else 0) for index in range(count)]


def _infer_role(position: int, count: int, text: str) -> str:
    lowered = text.casefold()
    if position == 1:
        return "title"
    if position == count:
        return "conclusion"
    for role, keywords in ROLE_KEYWORDS.items():
        if any(keyword in lowered for keyword in keywords):
            return role
    return "background" if position == 2 else "result"


def make_starting_pages(case_data: dict[str, Any], starting_path: str,
                        source_index: dict[str, Any] | None = None) -> dict[str, Any]:
    """Expose every real source slide and link it back to original research materials when possible."""
    inspected = inspect_deck(starting_path)
    source_slides = inspected.get("slides", [])
    count = len(source_slides)
    seconds = _allocate_seconds(count, case_data.get("requested_duration"))
    paper_candidates = [candidate for candidate in _collect_candidates(source_index or {})
                        if candidate["source"].get("suffix") != ".pptx"]
    prepared_paper = _prepare_paper_index(paper_candidates)
    pages = []
    for index, slide in enumerate(source_slides, 1):
        texts = [str(value) for value in slide.get("content_texts", slide.get("texts", [])) if str(value).strip()]
        title = texts[0] if texts else "Untitled source page"
        quote = "\n".join(texts).strip()
        original_notes = str(slide.get("notes", "") or "").strip()
        notes = original_notes or "Explain the source-bounded message, direct attention to the relevant evidence, and connect this page to the next without adding new facts."
        deck_evidence = []
        if quote:
            deck_evidence.append({"source": starting_path, "slide": index, "quote": quote,
                                  "role": "starting-deck content preservation"})
        if original_notes:
            deck_evidence.append({"source": starting_path, "slide": index, "quote": original_notes,
                                  "role": "starting-deck native-notes preservation"})
        paper_links = _paper_links(prepared_paper, "\n".join(texts + ([original_notes] if original_notes else [])))
        suggestions = _visual_suggestions(source_index or {}, "\n".join(texts), paper_links)
        evidence = paper_links + deck_evidence
        pages.append({
            "id": "p%02d" % index, "source_slide": index, "content_mode": "keep",
            "role": _infer_role(index, count, " ".join(texts)), "title": title,
            "body": texts[1:], "claim": title, "notes": notes, "seconds": seconds[index - 1],
            "evidence": evidence,
            "source_mapping": {"status": "linked_to_research_material" if paper_links else "starting_deck_only",
                               "paper_evidence_count": len(paper_links),
                               "method": "Exact quotes returned by auditable lexical/numeric/figure-label retrieval; relevance remains subject to Agent context review."},
            "visual_suggestions": suggestions,
        })
    return {"case_id": case_data["case_id"], "slide_count": count,
            "requested_slide_count": case_data.get("requested_slide_count"),
            "requested_duration": case_data.get("requested_duration"),
            "language": str(case_data["case"].get("language") or case_data["case"].get("output_language") or "source"),
            "audience": str(case_data["case"].get("audience") or case_data["case"].get("target_audience") or "as specified in task.md"),
            "edit_operations": infer_operations(case_data.get("task_text", "")),
            "paper_linkage": {"linked_pages": sum(bool(page["evidence"] and page["source_mapping"]["paper_evidence_count"]) for page in pages),
                              "starting_deck_only_pages": [index for index, page in enumerate(pages, 1) if not page["source_mapping"]["paper_evidence_count"]],
                              "candidate_sentences": len(paper_candidates)},
            "curation": {"status": "starting-deck", "instruction": "Verify each research-material link in context and replace weak lexical matches. For text changes set content_mode=edit; use slots for exact target placeholder indices. Keep unchanged science with content_mode=keep. visual_suggestions are not approved crops."},
            "pages": pages}


def make_auto_pages(case_data: dict[str, Any], source_index: dict[str, Any]) -> dict[str, Any]:
    case = case_data["case"]
    count = case_data.get("requested_slide_count") or 8
    count = max(4, min(16, count))
    title = str(case.get("title") or case.get("paper_title") or case.get("topic") or "Source-grounded academic presentation")
    task_quote = next((_norm(line).lstrip("# ").strip() for line in case_data.get("task_text", "").splitlines() if _norm(line)), "Academic presentation")
    task_source = case_data.get("task_path") or "task.md"
    pages: list[dict[str, Any]] = [{
        "id": "p01", "role": "title", "title": title[:180], "subtitle": "Editable draft with page-level evidence",
        "body": [], "claim": title[:180], "notes": "State the presentation purpose and source scope. Replace generic draft language during Agent curation.",
        "evidence": [{"source": task_source, "page": 1, "quote": task_quote}],
    }]
    candidates = _collect_candidates(source_index)
    used: set[str] = set()
    slots = max(1, count - 2)
    if slots >= 4:
        roles = ["question", "method", "result"]
        fillers = ["background", "result", "discussion", "method", "result"]
        while len(roles) < slots - 1:
            roles.append(fillers[(len(roles) - 3) % len(fillers)])
        roles.append("limitation")
    elif slots == 3:
        roles = ["question", "method_result", "limitation"]
    elif slots == 2:
        roles = ["question_method", "result_limitation"]
    else:
        roles = ["question_method_result_limitation"]
    for index, role in enumerate(roles, 2):
        pick_role = next((part for part in role.split("_") if part in ROLE_KEYWORDS), "result")
        selected = _pick(candidates, pick_role, used, 1)
        if not selected:
            selected = _pick(candidates, "result", used, 1)
        evidence = [_evidence(item["source"], item["page"], item["quote"]) for item in selected]
        body = [item["quote"] for item in selected]
        pages.append({
            "id": "p%02d" % index, "role": role, "title": ROLE_TITLES.get(role, role.replace("_", " / ").title()),
            "body": body, "claim": ROLE_TITLES.get(role, role.replace("_", " / ").title()),
            "notes": "Explain how this page advances the argument; distinguish source statements from interpretation. This fallback retains source wording for verification.",
            "evidence": evidence,
        })
    conclusion_items = _pick(candidates, "conclusion", used, 1) or _pick(candidates, "result", used, 1)
    pages.append({
        "id": "p%02d" % len(pages + [1]), "role": "conclusion", "title": ROLE_TITLES["conclusion"],
        "body": [item["quote"] for item in conclusion_items], "claim": ROLE_TITLES["conclusion"],
        "notes": "Close with conclusions explicitly supported by the cited material; state unresolved uncertainty rather than extending the findings.",
        "evidence": [_evidence(item["source"], item["page"], item["quote"]) for item in conclusion_items],
    })
    pages = pages[:count]
    seconds = _allocate_seconds(len(pages), case_data.get("requested_duration"))
    for index, page in enumerate(pages, 1):
        page["id"] = "p%02d" % index
        page["seconds"] = seconds[index - 1]
        page["content_mode"] = "edit"
    return {
        "case_id": case_data["case_id"], "slide_count": len(pages),
        "requested_slide_count": case_data.get("requested_slide_count"),
        "requested_duration": case_data.get("requested_duration"),
        "language": str(case.get("language") or case.get("output_language") or "source"),
        "audience": str(case.get("audience") or case.get("target_audience") or "as specified in task.md"),
        "edit_operations": infer_operations(case_data.get("task_text", "")),
        "curation": {"status": "fallback", "instruction": "Harness Agent should replace generic titles and source-dump bullets with concise, source-faithful claims before final rendering."},
        "pages": pages,
    }


def normalize_pages(document: dict[str, Any], case_data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(document, dict) or not isinstance(document.get("pages"), list):
        raise ValueError("pages.json must be an object containing a pages array")
    pages = document["pages"]
    if not 1 <= len(pages) <= 60:
        raise ValueError("pages array must contain 1–60 slides")
    for index, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            raise ValueError("page %d is not an object" % index)
        page.setdefault("id", "p%02d" % index)
        page.setdefault("role", "content")
        page["title"] = str(page.get("title") or "").strip()
        if not page["title"]:
            raise ValueError("page %d has an empty title" % index)
        body = page.get("body", [])
        if isinstance(body, str):
            body = [body]
        if not isinstance(body, list):
            raise ValueError("page %d body must be an array" % index)
        page["body"] = [str(item).strip() for item in body if str(item).strip()]
        page["notes"] = str(page.get("notes") or "").strip()
        evidence = page.get("evidence", [])
        if isinstance(evidence, dict):
            evidence = [evidence]
        page["evidence"] = evidence if isinstance(evidence, list) else []
        page.setdefault("claim", page["title"])
        try:
            page["seconds"] = max(0, int(round(float(page.get("seconds", 0)))))
        except (TypeError, ValueError):
            page["seconds"] = 0
        page["content_mode"] = str(page.get("content_mode") or ("keep" if page.get("source_slide") else "edit"))
    document["case_id"] = case_data["case_id"]
    document["slide_count"] = len(pages)
    document["requested_slide_count"] = case_data.get("requested_slide_count")
    document["requested_duration"] = case_data.get("requested_duration")
    document.setdefault("edit_operations", infer_operations(case_data.get("task_text", "")))
    return document


def outline_from_pages(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [{
        "page": index, "id": page["id"], "role": page["role"], "claim": page.get("claim", page["title"]),
        "title": page["title"], "evidence": page.get("evidence", []), "notes": page.get("notes", ""),
        "seconds": page.get("seconds", 0), "source_slide": page.get("source_slide"),
        "content_mode": page.get("content_mode"),
    } for index, page in enumerate(document["pages"], 1)]
