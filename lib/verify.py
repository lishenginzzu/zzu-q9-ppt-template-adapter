"""Cross-artifact verification for template-native academic slide adaptation."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Mapping

from .caseio import write_json
from .content import outline_from_pages
from .evidence import norm
from .ooxml import inspect_deck
from .result import build_final_result, write_result
from .template import layout_map_for_output

PIXEL_TOLERANCE_EMU = round(2 / 110 * 914400)


def _check(checks: list[dict[str, Any]], name: str, passed: bool, detail: Any, critical: bool = True) -> None:
    checks.append({"check": name, "result": "pass" if passed else "fail", "detail": detail, "critical": critical})


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _template_preserved(base: str | None, output: str) -> tuple[bool, Any]:
    if not base:
        return False, "No organizer template was available"
    prefixes = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")
    try:
        with zipfile.ZipFile(base) as source, zipfile.ZipFile(output) as generated:
            names = [name for name in source.namelist() if name.startswith(prefixes) and not name.endswith("/")]
            changed = [name for name in names if name not in generated.namelist() or source.read(name) != generated.read(name)]
            hashes = {name: _sha(generated.read(name)) for name in names if name in generated.namelist() and name not in changed}
        return not changed, {"base": base, "parts_checked": len(names), "changed_or_missing": changed,
                             "unchanged_sha256": hashes}
    except (OSError, zipfile.BadZipFile) as exc:
        return False, str(exc)


def _font_embedding(export: dict[str, Any]) -> tuple[bool, Any, bool]:
    lines = export.get("fonts", [])
    values = []
    for line in lines:
        match = re.search(r"\s+(yes|no)\s+(yes|no)\s+(yes|no)\s+\d+\s+\d+\s*$", line)
        if match:
            values.append(match.group(1))
    if not values:
        return True, "pdffonts unavailable or no parseable rows; inspect export_report.json", False
    return all(value == "yes" for value in values), {"fonts": len(values), "not_embedded": values.count("no")}, True


def _geometry_for_placeholder(ph: Mapping[str, Any] | None) -> dict[str, int] | None:
    if not ph:
        return None
    geometry = ph.get("geometry")
    if isinstance(geometry, dict):
        return {key: int(geometry[key]) for key in ("x", "y", "cx", "cy") if key in geometry}
    if all(ph.get(key) is not None for key in ("x", "y", "cx", "cy")):
        return {key: int(ph[key]) for key in ("x", "y", "cx", "cy")}
    return None


def _delta(first: Mapping[str, int] | None, second: Mapping[str, int] | None) -> int | None:
    if not first or not second:
        return None
    return max(abs(int(first[key]) - int(second[key])) for key in ("x", "y", "cx", "cy"))


def _master_ph(template_info: dict[str, Any], layout_part: str, kind: str) -> dict[str, Any] | None:
    layout = next((item for item in template_info.get("layouts", []) if item.get("part") == layout_part), None)
    if not layout:
        return None
    master = next((item for item in template_info.get("masters", []) if item.get("part") == layout.get("master_part")), None)
    return next((item for item in (master or {}).get("placeholders", []) if item.get("type") == kind), None)


def _expected_ph(template_info: dict[str, Any], layout_part: str, idx: int, kind: str) -> dict[str, Any] | None:
    layout = next((item for item in template_info.get("layouts", []) if item.get("part") == layout_part), None)
    if layout:
        ph = next((item for item in layout.get("placeholders", []) if int(item.get("idx", 0)) == idx), None)
        if ph:
            return ph
    return _master_ph(template_info, layout_part, kind)


def _fallback_geometry(build_slide: dict[str, Any], kind: str) -> dict[str, int] | None:
    needle = "slide-number" if kind == "sldNum" else "footer"
    for item in build_slide.get("layout_fallbacks", []):
        if needle in str(item.get("reason", "")) and isinstance(item.get("geometry"), dict):
            return item["geometry"]
    return None


def _geometry_audit(actual: dict[str, Any], build: dict[str, Any], template_info: dict[str, Any],
                    document: dict[str, Any], archive: zipfile.ZipFile) -> tuple[dict[str, Any], list[str]]:
    pages = document.get("pages", [])
    build_by_number = {int(item["slide"]): item for item in build.get("slides", [])}
    records = []
    failures = []
    for slide in actual.get("slides", []):
        number = int(slide["number"])
        build_slide = build_by_number.get(number, {})
        layout_part = slide.get("layout_part")
        placeholders = slide.get("placeholders", [])
        title = next((item for item in placeholders if item.get("type") in ("title", "ctrTitle")), None)
        footer = next((item for item in placeholders if item.get("type") == "ftr"), None)
        number_ph = next((item for item in placeholders if item.get("type") == "sldNum"), None)
        title_geometry = _geometry_for_placeholder(title)
        if title_geometry is None and title:
            title_geometry = _geometry_for_placeholder(_expected_ph(template_info, layout_part, int(title["idx"]), title["type"]))
        footer_geometry = _geometry_for_placeholder(footer)
        if footer_geometry is None and footer:
            footer_geometry = _geometry_for_placeholder(_expected_ph(template_info, layout_part, int(footer["idx"]), "ftr"))
        number_geometry = _geometry_for_placeholder(number_ph)
        if number_geometry is None and number_ph:
            number_geometry = _geometry_for_placeholder(_expected_ph(template_info, layout_part, int(number_ph["idx"]), "sldNum"))
        footer_fallback = False
        number_fallback = False
        if footer_geometry is None:
            footer_geometry = _fallback_geometry(build_slide, "ftr")
            footer_fallback = footer_geometry is not None
        if number_geometry is None:
            number_geometry = _fallback_geometry(build_slide, "sldNum")
            number_fallback = number_geometry is not None
        geometry_deviations = []
        for ph in placeholders:
            if ph.get("type") not in ("title", "ctrTitle", "body", "obj", "subTitle"):
                continue
            own = _geometry_for_placeholder(ph)
            if own is None:
                continue
            expected = _geometry_for_placeholder(_expected_ph(template_info, layout_part, int(ph["idx"]), ph["type"]))
            delta = _delta(own, expected)
            if delta is not None and delta > PIXEL_TOLERANCE_EMU:
                documented_reflow = ph["type"] not in ("title", "ctrTitle") and bool(build_slide.get("layout_fallbacks"))
                geometry_deviations.append({"idx": ph["idx"], "type": ph["type"], "delta_emu": delta,
                                            "delta_px_at_110dpi": round(delta / 914400 * 110, 3),
                                            "documented_reflow": documented_reflow})
        part = slide.get("part")
        xml = archive.read(part) if part in archive.namelist() else b""
        has_number_field = b'slidenum' in xml
        record = {"slide": number, "layout_part": layout_part,
                  "layout_matches_build": layout_part == build_slide.get("layout_part"),
                  "title_geometry": title_geometry, "footer_geometry": footer_geometry,
                  "slide_number_geometry": number_geometry, "footer_fallback": footer_fallback,
                  "slide_number_fallback": number_fallback, "slide_number_field": has_number_field,
                  "placeholder_geometry_deviations": geometry_deviations,
                  "blocking_placeholder_geometry_deviations": [item for item in geometry_deviations if not item.get("documented_reflow")],
                  "placeholder_count": len(placeholders)}
        records.append(record)
        if not record["layout_matches_build"]:
            failures.append("slide %d layout relationship differs from build record" % number)
        if record["blocking_placeholder_geometry_deviations"]:
            failures.append("slide %d has undocumented or title placeholder geometry deviations above 2 px" % number)
        if not has_number_field:
            failures.append("slide %d lacks an editable slidenum field" % number)
        if number > 1 and title_geometry is None:
            failures.append("slide %d has no resolvable title placeholder geometry" % number)
        if footer_geometry is None:
            failures.append("slide %d has neither inherited footer nor recorded fallback" % number)
        if number_geometry is None:
            failures.append("slide %d has neither inherited slide number nor recorded fallback" % number)
    content_records = [record for record in records if record["slide"] > 1 and
                       str(pages[record["slide"] - 1].get("role", "")).casefold() not in ("title", "cover")]
    for key, label in (("title_geometry", "title"), ("footer_geometry", "footer"), ("slide_number_geometry", "slide number")):
        population = content_records if key == "title_geometry" else records
        geometries = [tuple(item[key].get(k) for k in ("x", "y", "cx", "cy")) for item in population if item.get(key)]
        if not geometries:
            continue
        modal = Counter(geometries).most_common(1)[0][0]
        reference = dict(zip(("x", "y", "cx", "cy"), modal))
        for item in population:
            delta = _delta(item.get(key), reference)
            item[label + "_delta_from_modal_emu"] = delta
            if delta is not None and delta > PIXEL_TOLERANCE_EMU:
                failures.append("slide %d %s position differs from the deck modal position by more than 2 px" % (item["slide"], label))
    return {"tolerance_px": 2, "reference_dpi": 110, "tolerance_emu": PIXEL_TOLERANCE_EMU,
            "slides": records}, list(dict.fromkeys(failures))


def _citation_audit(document: dict[str, Any], source_index: dict[str, Any]) -> list[dict[str, Any]]:
    source_text = ""
    for source in source_index.get("sources", []):
        if source.get("status") == "failed":
            continue
        try:
            source_text += "\n" + Path(source["extracted_text"]).read_text(encoding="utf-8")
        except (OSError, UnicodeError, KeyError):
            pass
    folded_source = norm(source_text).casefold()
    pattern = re.compile(r"(?i)\b(?:fig(?:ure)?s?\.?|tables?)\s*(S?\d+(?:[.:-]\d+)*[A-Z]?)|(?:图|表)\s*(S?\d+(?:[.:-]\d+)*[A-Z]?)")
    records = []
    for number, page in enumerate(document.get("pages", []), 1):
        text = " ".join([str(page.get("title", "")), *page.get("body", []), str(page.get("notes", ""))])
        for match in pattern.finditer(text):
            label = norm(match.group(0))
            if not label:
                continue
            records.append({"slide": number, "label": label,
                            "result": "pass" if label.casefold() in folded_source else "fail"})
    return records


def _native_parts_audit(build: dict[str, Any], deck: Path) -> tuple[bool, list[dict[str, Any]]]:
    expected = []
    for slide in build.get("slides", []):
        for item in slide.get("imported_parts", []):
            expected.append(item)
    failures = []
    with zipfile.ZipFile(deck) as archive:
        names = set(archive.namelist())
        for item in expected:
            target = item.get("target")
            if target not in names or _sha(archive.read(target)) != item.get("sha256"):
                failures.append(item)
    return not failures, {"related_parts_checked": len(expected), "changed_or_missing": failures,
                          "scope": "Imported media/charts/other related part payloads retain source SHA-256; relationship targets are intentionally rebound."}


def _pdf_title_ok(title: str, pdf_text: str) -> bool:
    normalize = lambda value: norm(unicodedata.normalize("NFKC", value)).casefold()
    wanted, observed = normalize(title), normalize(pdf_text)
    if not wanted:
        return True
    if wanted in observed:
        return True
    tokens = [token for token in re.split(r"\s+", wanted) if len(token) > 1]
    return bool(tokens) and sum(token in observed for token in tokens) / len(tokens) >= 0.90


def _valid_review(out: Path, deck: Path, export: dict[str, Any], page_count: int) -> tuple[bool, Any]:
    try:
        review = json.loads((out / "visual_review.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False, "Pending: the Agent must open every final page PNG and then run the review command"
    deck_hash = hashlib.sha256(deck.read_bytes()).hexdigest() if deck.is_file() else None
    pages = review.get("pages", [])
    valid = (review.get("status") == "pass" and review.get("all_pages_opened") is True and
             review.get("deck_sha256") == deck_hash and review.get("deck_sha256") == export.get("deck_sha256") and
             len(pages) == page_count and all(item.get("inspected") is True for item in pages) and
             not review.get("unresolved_issues"))
    return valid, review


def verify_and_write(case_data: dict[str, Any], out_dir: str | Path, document: dict[str, Any],
                     source_index: dict[str, Any], evidence: list[dict[str, Any]],
                     evidence_checks: list[dict[str, Any]], build: dict[str, Any], export: dict[str, Any],
                     change_log: list[dict[str, Any]], missing: list[dict[str, Any]], uncertainty: list[str],
                     curated_contract: dict[str, Any] | None, deck_path: str | Path, template_path: str | None,
                     template_info: dict[str, Any]) -> dict[str, Any]:
    out = Path(out_dir)
    deck = Path(deck_path)
    pages = document.get("pages", [])
    checks: list[dict[str, Any]] = list(evidence_checks)
    requested = case_data.get("requested_slide_count")
    _check(checks, "requested slide count", requested is None or requested == len(pages),
           {"requested": requested, "actual": len(pages), "source": case_data.get("slide_count_source")})
    duration = case_data.get("requested_duration")
    actual_seconds = sum(int(page.get("seconds", 0)) for page in pages)
    _check(checks, "speaker timing budget", duration is None or abs(actual_seconds - int(duration)) <= max(1, int(duration) * 0.01),
           {"requested_seconds": duration, "allocated_seconds": actual_seconds, "source": case_data.get("duration_source")})
    _check(checks, "minimum evidence coverage", len(evidence) >= min(5, len(pages)),
           {"evidence_items": len(evidence), "required_minimum": min(5, len(pages))})
    notes_ok = all(str(page.get("notes", "")).strip() for page in pages)
    _check(checks, "speaker notes on every slide", notes_ok, "Nonempty native notes required on every page")
    notes_distinct = all(norm(" ".join(page.get("body", []))) != norm(page.get("notes")) for page in pages)
    _check(checks, "notes add presentation guidance", notes_distinct, "Notes must not merely duplicate visible bullets", critical=False)
    roles = {str(page.get("role", "")).casefold() for page in pages}
    narrative = {
        "question": any(any(word in role for word in ("question", "background", "title", "opening")) for role in roles),
        "method": any(any(word in role for word in ("method", "approach", "design")) for role in roles),
        "result": any(any(word in role for word in ("result", "finding", "evaluation")) for role in roles),
        "limitation": any(any(word in role for word in ("limitation", "uncertainty", "caveat")) for role in roles),
        "conclusion": any(any(word in role for word in ("conclusion", "takeaway", "summary")) for role in roles),
    }
    _check(checks, "research narrative roles", all(narrative.values()), narrative)
    _check(checks, "no unresolved text overflow", not build.get("overflow"), build.get("overflow", []))
    _check(checks, "all requested visuals and related parts resolved", not build.get("errors"), build.get("errors", []))
    aspect_failures = []
    for item in build.get("media", []):
        geometry = item.get("geometry") or {}
        if item.get("width") and item.get("height") and geometry.get("cx") and geometry.get("cy"):
            source_ratio = item["width"] / item["height"]
            shown_ratio = geometry["cx"] / geometry["cy"]
            if abs(source_ratio - shown_ratio) / source_ratio > 0.01:
                aspect_failures.append(item)
    for slide in build.get("slides", []):
        for item in slide.get("scaled_shapes", []):
            if item.get("aspect_ratio_delta", 0) > 0.01:
                aspect_failures.append({"slide": slide.get("slide"), **item})
    _check(checks, "source visuals preserve aspect ratio", not aspect_failures, aspect_failures or "All measured picture/group transforms use uniform scaling")
    actual = None
    geometry_report = {"slides": []}
    native_detail = {}
    try:
        with zipfile.ZipFile(deck) as archive:
            corrupt = archive.testzip()
            actual = inspect_deck(deck)
            autofit = []
            for slide in actual.get("slides", []):
                data = archive.read(slide["part"])
                if b"normAutofit" in data or b"spAutoFit" in data:
                    autofit.append(slide["part"])
            geometry_report, geometry_failures = _geometry_audit(actual, build, template_info, document, archive)
            _check(checks, "editable PPTX package opens", corrupt is None,
                   {"bytes": deck.stat().st_size, "zip_error": corrupt})
            _check(checks, "PPTX slide order and count", len(actual["slides"]) == len(pages),
                   {"pptx": len(actual["slides"]), "pages_json": len(pages)})
            _check(checks, "actual slide-layout relationship per slide",
                   all(slide.get("layout_part") for slide in actual["slides"]),
                   [slide["number"] for slide in actual["slides"] if not slide.get("layout_part")])
            _check(checks, "native notes and slide-number relationships",
                   all(slide.get("notes", "").strip() for slide in actual["slides"]),
                   [slide["number"] for slide in actual["slides"] if not slide.get("notes", "").strip()])
            _check(checks, "automatic text compression disabled", not autofit, autofit or "No normAutofit/spAutoFit in final slide parts")
            _check(checks, "placeholder inheritance and 2 px batch consistency", not geometry_failures,
                   geometry_failures or "Titles, footers and page numbers pass the 2 px rule; body deviations, if any, have explicit reflow records")
            native_ok, native_detail = _native_parts_audit(build, deck)
            _check(checks, "imported native scientific objects retain payload hashes", native_ok, native_detail)
    except Exception as exc:
        _check(checks, "editable PPTX package opens", False, str(exc))
        geometry_failures = [str(exc)]
    preserved, preservation_detail = _template_preserved(template_path, str(deck))
    _check(checks, "organizer master/layout/theme byte-identical", preserved, preservation_detail, critical=template_path is not None)
    # Saved editable content and notes must agree with the authoritative page model.
    roundtrip_failures = []
    if actual:
        for number, page in enumerate(pages, 1):
            slide = actual["slides"][number - 1]
            visible = norm(" ".join(slide.get("content_texts", slide.get("texts", []))))
            if page.get("content_mode") == "edit" or not page.get("source_slide"):
                if norm(page.get("title")) not in visible:
                    roundtrip_failures.append({"slide": number, "field": "title", "expected": page.get("title")})
                for bullet in page.get("body", []):
                    if norm(bullet) and norm(bullet) not in visible:
                        roundtrip_failures.append({"slide": number, "field": "body", "expected": bullet})
            if norm(page.get("notes")) not in norm(slide.get("notes")):
                roundtrip_failures.append({"slide": number, "field": "notes"})
        for report in build.get("slides", []):
            if report.get("edit_mode") == "adapt" and not report.get("content_preserved", True):
                page = pages[int(report["slide"]) - 1]
                if page.get("content_mode") == "keep":
                    roundtrip_failures.append({"slide": report["slide"], "field": "content preservation",
                                               "reason": "Source scientific text changed despite content_mode=keep; if intentional, use content_mode=edit"})
    _check(checks, "saved PPTX text/notes roundtrip", not roundtrip_failures, roundtrip_failures or "Final editable text and notes match the page model and keep/edit scope")
    citations = _citation_audit(document, source_index)
    bad_citations = [item for item in citations if item["result"] == "fail"]
    _check(checks, "figure/table references exist in supplied sources", not bad_citations,
           bad_citations or citations or "No explicit figure/table labels used")
    write_json(out / "citation_audit.json", citations)
    pdf_ok = bool(export.get("pdf")) and (out / str(export.get("pdf"))).is_file()
    _check(checks, "real PDF export from final PPTX", pdf_ok, export.get("errors", []))
    _check(checks, "PDF page count", export.get("page_count") == len(pages),
           {"pdf": export.get("page_count"), "pptx": len(pages)})
    previews = export.get("previews", [])
    previews_ok = len(previews) == len(pages) and all(item.get("bytes", 0) >= 1000 and item.get("dimensions") for item in previews)
    _check(checks, "nonblank per-page PNG previews", previews_ok,
           {"count": len(previews), "small_or_invalid": [item for item in previews if item.get("bytes", 0) < 1000 or not item.get("dimensions")]})
    if previews:
        dimensions = {tuple(item.get("dimensions") or []) for item in previews}
        _check(checks, "consistent preview page geometry", len(dimensions) == 1, sorted(dimensions))
    pdf_title_failures = []
    pdf_pages = export.get("pdf_visible_text_pages") or export.get("pdf_text_pages", [])
    if actual and pdf_pages:
        for number, page in enumerate(pages, 1):
            title = page.get("title") if page.get("content_mode") == "edit" or not page.get("source_slide") else (actual["slides"][number - 1].get("content_texts") or [""])[0]
            if number <= len(pdf_pages) and not _pdf_title_ok(str(title), pdf_pages[number - 1]):
                pdf_title_failures.append({"slide": number, "title": title})
        _check(checks, "PPTX/PDF page titles agree", not pdf_title_failures, pdf_title_failures or "Every saved slide title is recoverable on its exported PDF page")
    visible_pages = export.get("pdf_visible_text_pages", [])
    if visible_pages:
        invisible_footers = []
        for number, page in enumerate(pages, 1):
            if number > len(visible_pages):
                continue
            visible = norm(visible_pages[number - 1]).casefold()
            custom_footer = str(page.get("footer", "") or "").strip()
            if custom_footer:
                visible_ok = norm(custom_footer).casefold() in visible
            else:
                visible_ok = not page.get("evidence") or "sources" in visible or "来源" in visible
            if not visible_ok:
                invisible_footers.append(number)
        _check(checks, "footer text is visibly rendered, not hidden in the PDF text layer", not invisible_footers,
               invisible_footers or "Footer/source text appears in Poppler's visible PDF text objects on every evidence-bearing page")
    fonts_ok, font_detail, fonts_measured = _font_embedding(export)
    _check(checks, "exported PDF fonts embedded", fonts_ok, font_detail, critical=fonts_measured)
    review_ok, review_detail = _valid_review(out, deck, export, len(pages))
    _check(checks, "agent opened every final rendered page", review_ok, review_detail)
    # Public replay records bind source, target, editable deck, export and per-page expectations together.
    layout_map = {"template": layout_map_for_output(template_info), "slides": build.get("slides", []),
                  "slide_width": build.get("slide_width"), "slide_height": build.get("slide_height"),
                  "geometry_tolerance": {"px": 2, "dpi": 110, "emu": PIXEL_TOLERANCE_EMU},
                  "template_preservation": preservation_detail, "media": build.get("media", [])}
    write_json(out / "layout_map.json", layout_map)
    write_json(out / "template.json", {"inspection": layout_map_for_output(template_info), "integrity": preservation_detail})
    write_json(out / "template_integrity.json", preservation_detail)
    write_json(out / "geometry_report.json", geometry_report)
    write_json(out / "preservation.json", {"slides": build.get("preservation", []), "native_parts": native_detail})
    content_diff = {"slides": [{"slide": item.get("slide"), "source_slide": item.get("source_slide"),
                                "source_texts": item.get("source_scientific_texts", []),
                                "final_texts": item.get("final_scientific_texts", []),
                                "content_preserved": item.get("content_preserved"),
                                "layout": item.get("layout")} for item in build.get("slides", [])]}
    write_json(out / "content_diff.json", content_diff)
    page_report = []
    for number, page in enumerate(pages, 1):
        build_slide = next((item for item in build.get("slides", []) if int(item.get("slide")) == number), {})
        related = [item for item in checks if item.get("check", "").startswith("slide %d " % number)]
        geometry = next((item for item in geometry_report.get("slides", []) if item.get("slide") == number), {})
        preview = previews[number - 1]["file"] if number <= len(previews) else None
        page_report.append({"slide": number, "page_id": page.get("id"), "role": page.get("role"),
                            "source_slide": page.get("source_slide"), "content_mode": page.get("content_mode"),
                            "claim": page.get("claim"), "title": page.get("title"), "body": page.get("body", []),
                            "notes": page.get("notes"), "seconds": page.get("seconds", 0),
                            "evidence": [item for item in evidence if item.get("slide") == number],
                            "layout": build_slide.get("layout"), "layout_part": build_slide.get("layout_part"),
                            "placeholders": build_slide.get("placeholders", []), "text_fit": build_slide.get("text_fit", []),
                            "geometry": geometry, "preview": preview, "verification": related,
                            "layout_fallbacks": build_slide.get("layout_fallbacks", [])})
    write_json(out / "page_report.json", {"case_id": case_data["case_id"], "pages": page_report})
    write_json(out / "page_gold.json", {"case_id": case_data["case_id"], "deck_sha256": hashlib.sha256(deck.read_bytes()).hexdigest() if deck.is_file() else None,
                                       "source_materials": [{"path": item.get("path"), "sha256": item.get("sha256")} for item in source_index.get("sources", [])],
                                       "pages": page_report})
    write_json(out / "change_log.json", change_log)
    artifacts = {"editable_source": deck.name, "exports": [name for name in [export.get("pdf")] if name],
                 "preview": previews[0]["file"] if previews else None,
                 "previews": [item["file"] for item in previews], "pdf": export.get("pdf"),
                 "pages": "pages.json", "outline": "outline.json", "evidence": "evidence.json",
                 "template": "template.json", "layout_map": "layout_map.json", "geometry": "geometry_report.json",
                 "page_report": "page_report.json", "page_gold": "page_gold.json", "preservation": "preservation.json",
                 "citation_audit": "citation_audit.json", "content_diff": "content_diff.json",
                 "source_index": "source_index.json", "run_log": "run_log.json", "visual_review": "visual_review.json"}
    context = {"artifacts": artifacts, "document": document, "evidence": evidence,
               "outline": outline_from_pages(document), "layout_map": layout_map,
               "template": {"inspection": layout_map_for_output(template_info), "integrity": preservation_detail},
               "geometry": geometry_report, "page_report": page_report, "preservation": build.get("preservation", []),
               "citation_audit": citations, "verification": checks, "missing_information": missing,
               "content_diff": content_diff,
               "visual_review": review_detail if isinstance(review_detail, dict) else {"status": "pending", "detail": review_detail},
               "render": {"pdf": export.get("pdf"), "page_count": export.get("page_count"),
                          "previews": [item["file"] for item in previews], "deck_sha256": export.get("deck_sha256")},
               "run_log": {"build_seconds": build.get("build_seconds"), "export_events": export.get("events", []),
                           "one_case_only": True},
               "uncertainty": uncertainty, "source_index": source_index, "change_log": change_log,
               "input_provenance": [{"source_id": item.get("id"), "path": item.get("path"), "sha256": item.get("sha256"),
                                     "bytes": item.get("bytes")} for item in source_index.get("sources", []) if item.get("name") != "task.md"]}
    result, contract_missing = build_final_result(case_data, context, curated_contract)
    _check(checks, "output_contract required fields", not contract_missing,
           contract_missing or "Every required key has a non-empty value")
    result["verification"] = checks
    contract_fields = set(case_data.get("contract_fields", []))
    if "template_integrity" not in contract_fields:
        result["template_integrity"] = preservation_detail
    if "geometry_report" not in contract_fields:
        result["geometry_report"] = geometry_report
    render_detail = {"pdf": export.get("pdf"), "page_count": export.get("page_count"),
                     "previews": [item["file"] for item in previews], "deck_sha256": export.get("deck_sha256")}
    if "render" not in contract_fields:
        result["render"] = render_detail
    result["review_record"] = review_detail
    if "visual_review" not in contract_fields:
        result["visual_review"] = review_detail
    critical_failures = [item for item in checks if item.get("result") == "fail" and item.get("critical", True)]
    input_blocking = [item for item in missing if str(item.get("field", "")).startswith(("case", "output_contract", "materials", "task.md", "source:"))]
    if critical_failures or result.get("missing_information"):
        status = "blocked" if contract_missing or input_blocking or case_data["parse"]["status"] == "failed" else "incomplete"
    else:
        status = "complete"
    result["case_status"] = status
    for field in case_data.get("contract_fields", []):
        if field.casefold().replace("-", "_") in ("status", "case_status", "completion_status"):
            result[field] = status
    result["uncertainty"] = list(dict.fromkeys(str(item) for item in uncertainty))
    result["summary"] = {"checks_passed": sum(item.get("result") == "pass" for item in checks),
                         "checks_failed": sum(item.get("result") == "fail" for item in checks),
                         "critical_failures": [item.get("check") for item in critical_failures]}
    write_json(out / "verification.json", {"checks": checks, "summary": result["summary"]})
    write_result(out, result)
    return result
