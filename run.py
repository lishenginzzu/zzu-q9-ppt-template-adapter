#!/usr/bin/env python3
"""Single-case CLI for source-bound academic PPT template adaptation: prepare -> build -> review."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.adapt import adapt_deck
from lib.caseio import choose_presentations, load_case, read_json, write_json
from lib.content import make_auto_pages, make_starting_pages, normalize_pages, outline_from_pages
from lib.evidence import verify_page_evidence
from lib.exporter import export_deck
from lib.independent import run_independent_audit
from lib.ooxml import build_deck, inspect_deck
from lib.result import initial_result, write_result
from lib.sources import extract_materials, probe_environment, resolve_visual
from lib.template import inspect_template, layout_map_for_output
from lib.verify import verify_and_write


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _compact_failures(checks: list[dict[str, Any]], limit: int = 12) -> list[dict[str, Any]]:
    items = []
    for item in checks:
        if item.get("result") != "fail":
            continue
        detail = item.get("detail")
        text = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
        if len(text) > 220:
            text = text[:217] + "..."
        items.append({"check": item.get("check"), "critical": item.get("critical", True), "detail": text})
        if len(items) >= limit:
            break
    return items


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_presentations(case_data: dict[str, Any], template_arg: str | None,
                           starting_arg: str | None) -> tuple[str | None, str | None]:
    auto_template, auto_starting = choose_presentations(case_data.get("materials", []), case_data.get("task_text", ""))
    template = str(Path(template_arg).resolve()) if template_arg else auto_template
    starting = str(Path(starting_arg).resolve()) if starting_arg else auto_starting
    return template, starting


def _load_contract_values(work: Path, explicit_path: str | None) -> dict[str, Any] | None:
    path = Path(explicit_path) if explicit_path else work / "contract_values.json"
    if not path.is_file():
        return None
    data = read_json(path, None)
    if not isinstance(data, dict):
        return None
    values = data.get("values") if isinstance(data.get("values"), dict) else data
    return values if isinstance(values, dict) else None


def _update_run_log(out: Path, updates: dict[str, Any]) -> dict[str, Any]:
    log = read_json(out / "run_log.json", {"one_case_only": True, "stages": []})
    if not isinstance(log, dict):
        log = {"one_case_only": True, "stages": []}
    log["one_case_only"] = True
    log.update(updates)
    write_json(out / "run_log.json", log)
    return log


def cmd_prepare(args: argparse.Namespace) -> int:
    started = time.monotonic()
    out = Path(args.out).resolve()
    work = Path(args.work).resolve()
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)

    case_data = load_case(args.case)
    probe = probe_environment(work)
    write_json(out / "probe.json", probe)

    source_index, source_missing = extract_materials(case_data.get("materials", []), work, out)
    template_path, starting_path = _resolve_presentations(case_data, args.template, args.starting)

    template_info = inspect_template(template_path) if template_path else {"layouts": [], "masters": []}
    write_json(work / "template_map.json", template_info)
    write_json(work / "layout_map.json", layout_map_for_output(template_info))

    starting_info = None
    if starting_path:
        starting_info = inspect_deck(starting_path)
        write_json(work / "starting_deck.json", starting_info)

    if starting_path:
        pages_doc = make_starting_pages(case_data, starting_path, source_index)
    else:
        pages_doc = make_auto_pages(case_data, source_index)
    write_json(work / "pages.json", pages_doc)

    missing = list(case_data.get("missing_information", [])) + list(source_missing)
    if not template_path:
        missing.append({"field": "materials:template", "reason": "No target PPTX template discovered in case inputs"})

    brief = {
        "case_id": case_data.get("case_id"),
        "parse": case_data.get("parse"),
        "requested_slide_count": case_data.get("requested_slide_count"),
        "slide_count_source": case_data.get("slide_count_source"),
        "requested_duration": case_data.get("requested_duration"),
        "duration_source": case_data.get("duration_source"),
        "template": template_path,
        "starting_deck": starting_path,
        "layout_count": len(template_info.get("layouts", [])),
        "master_count": len(template_info.get("masters", [])),
        "starting_slide_count": len((starting_info or {}).get("slides", [])),
        "contract_fields": case_data.get("contract_fields", []),
        "required_fields": case_data.get("required_fields", []),
        "paper_linkage": pages_doc.get("paper_linkage"),
        "missing_information": missing,
        "materials": [{"name": item.get("name"), "path": item.get("path"), "origin": item.get("origin")}
                      for item in case_data.get("materials", [])],
    }
    write_json(work / "brief.json", brief)

    # Save an honest initial result early in case the run hits a time or request budget.
    initial_result(case_data, out)
    elapsed = round(time.monotonic() - started, 3)
    _update_run_log(out, {"case_id": case_data.get("case_id"), "prepare_seconds": elapsed,
                          "prepared_at_utc": _utc_now()})

    print(json.dumps({
        "stage": "prepare",
        "case_id": case_data.get("case_id"),
        "template": template_path,
        "starting_deck": starting_path,
        "draft_slides": len(pages_doc.get("pages", [])),
        "work": str(work),
        "out": str(out),
        "prepare_seconds": elapsed,
    }, ensure_ascii=False))
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    started = time.monotonic()
    out = Path(args.out).resolve()
    work = Path(args.work).resolve()
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)

    case_data = load_case(args.case)
    source_index = read_json(out / "source_index.json", None)
    source_missing: list[dict[str, Any]] = []
    if not isinstance(source_index, dict) or not source_index.get("sources"):
        source_index, source_missing = extract_materials(case_data.get("materials", []), work, out)

    template_path, starting_path = _resolve_presentations(case_data, args.template, args.starting)
    template_info = inspect_template(template_path) if template_path else {"layouts": [], "masters": []}

    pages_path = Path(args.pages).resolve() if args.pages else work / "pages.json"
    raw_pages = read_json(pages_path, None)
    if raw_pages is None:
        raise SystemExit("Missing pages.json at " + str(pages_path))
    document = normalize_pages(raw_pages, case_data)
    write_json(out / "pages.json", document)
    write_json(out / "outline.json", outline_from_pages(document))

    visual_paths: dict[str, str] = {}
    visual_errors: list[dict[str, Any]] = []
    for page in document.get("pages", []):
        if page.get("visual"):
            resolved, error = resolve_visual(page, case_data.get("materials", []), work)
            if resolved:
                visual_paths[str(page["id"])] = resolved
            if error:
                visual_errors.append(error)

    evidence, evidence_checks = verify_page_evidence(document, source_index)
    write_json(out / "evidence.json", evidence)

    deck_path = out / "deck.pptx"
    build_start = time.monotonic()
    if starting_path and template_path:
        build = adapt_deck(template_path, starting_path, document["pages"], visual_paths, deck_path, work)
    else:
        build = build_deck(template_path, document["pages"], visual_paths, deck_path, work)
    build["build_seconds"] = round(time.monotonic() - build_start, 3)
    if visual_errors:
        build.setdefault("errors", []).extend(visual_errors)
    write_json(work / "build_report.json", build)

    export_start = time.monotonic()
    export = export_deck(deck_path, out)
    export_seconds = round(time.monotonic() - export_start, 3)

    curated_contract = _load_contract_values(work, args.contract_values)
    missing = list(case_data.get("missing_information", [])) + list(source_missing)
    if not template_path:
        missing.append({"field": "materials:template", "reason": "No target PPTX template supplied"})
    uncertainty: list[str] = []
    for src in source_index.get("sources", []):
        if src.get("status") != "ok":
            uncertainty.append("Source %s extraction status: %s" % (src.get("name"), src.get("status")))
    for err in export.get("errors", []):
        uncertainty.append(str(err))

    change_log = [
        {"stage": "build", "timestamp_utc": _utc_now(), "template": template_path,
         "starting_deck": starting_path, "slide_count": len(document.get("pages", [])),
         "deck_sha256": _sha256(deck_path), "writer": build.get("writer")}
    ]

    _update_run_log(out, {
        "case_id": case_data.get("case_id"),
        "build_seconds": build["build_seconds"],
        "export_seconds": export_seconds,
        "total_build_stage_seconds": round(time.monotonic() - started, 3),
        "export_events": export.get("events", []),
        "built_at_utc": _utc_now(),
    })

    result = verify_and_write(
        case_data, out, document, source_index, evidence, evidence_checks,
        build, export, change_log, missing, uncertainty, curated_contract,
        deck_path, template_path, template_info,
    )

    print(json.dumps({
        "stage": "build",
        "case_id": case_data.get("case_id"),
        "case_status": result.get("case_status"),
        "summary": result.get("summary"),
        "failed_checks": _compact_failures(result.get("verification", [])),
        "deck": str(deck_path),
        "pdf": export.get("pdf"),
        "previews": len(export.get("previews", [])),
    }, ensure_ascii=False))
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    started = time.monotonic()
    out = Path(args.out).resolve()
    work = Path(args.work).resolve()
    case_data = load_case(args.case)
    template_path, starting_path = _resolve_presentations(case_data, args.template, args.starting)
    template_info = inspect_template(template_path) if template_path else {"layouts": [], "masters": []}

    pages_path = Path(args.pages).resolve() if args.pages else (out / "pages.json" if (out / "pages.json").is_file() else work / "pages.json")
    document = normalize_pages(read_json(pages_path, {}), case_data)
    source_index = read_json(out / "source_index.json", None)
    source_missing: list[dict[str, Any]] = []
    if not isinstance(source_index, dict) or not source_index.get("sources"):
        source_index, source_missing = extract_materials(case_data.get("materials", []), work, out)

    deck_path = out / "deck.pptx"
    deck_hash = _sha256(deck_path)
    export = read_json(out / "export_report.json", {})
    build = read_json(work / "build_report.json", {"slides": []})
    previews = export.get("previews", [])
    pages = document.get("pages", [])

    unresolved = [item.strip() for item in (args.issues or []) if item and item.strip()]
    reviewed_pages = []
    all_exist = bool(pages)
    for index in range(1, len(pages) + 1):
        preview_name = previews[index - 1]["file"] if index <= len(previews) else ("page-%02d.png" % index)
        exists = (out / preview_name).is_file()
        all_exist = all_exist and exists
        reviewed_pages.append({"slide": index, "preview": preview_name, "inspected": exists})

    review_ok = (not unresolved and bool(deck_hash) and deck_hash == export.get("deck_sha256") and
                 all_exist and len(reviewed_pages) == len(pages))
    review_record = {
        "status": "pass" if review_ok else "fail",
        "all_pages_opened": all_exist,
        "deck_sha256": deck_hash,
        "export_deck_sha256": export.get("deck_sha256"),
        "review_note": (args.review_note or "").strip(),
        "unresolved_issues": unresolved,
        "pages": reviewed_pages,
        "timestamp_utc": _utc_now(),
    }
    write_json(out / "visual_review.json", review_record)

    evidence, evidence_checks = verify_page_evidence(document, source_index)
    write_json(out / "evidence.json", evidence)

    curated_contract = _load_contract_values(work, args.contract_values)
    missing = list(case_data.get("missing_information", [])) + list(source_missing)
    uncertainty = list(read_json(out / "result.json", {}).get("uncertainty", []))
    change_log = read_json(out / "change_log.json", [])
    if not isinstance(change_log, list):
        change_log = []
    change_log.append({
        "stage": "review",
        "timestamp_utc": _utc_now(),
        "review_status": review_record["status"],
        "review_note": review_record["review_note"],
        "unresolved_issues": unresolved,
        "deck_sha256": deck_hash,
    })

    result = verify_and_write(
        case_data, out, document, source_index, evidence, evidence_checks,
        build, export, change_log, missing, uncertainty, curated_contract,
        deck_path, template_path, template_info,
    )

    audit = run_independent_audit(case_data, out, work, template_path)
    checks = list(result.get("verification", []))
    checks.append({
        "check": "independent audit passes",
        "result": "pass" if audit.get("status") == "pass" else "fail",
        "detail": audit.get("critical_failures", []) or "Fresh source extraction, OOXML audit, and independent rerender passed",
        "critical": True,
    })
    result["verification"] = checks
    contract_fields = set(case_data.get("contract_fields", []))
    if "independent_audit" not in contract_fields:
        result["independent_audit"] = audit
    critical_failures = [item for item in checks if item.get("result") == "fail" and item.get("critical", True)]
    if critical_failures and result.get("case_status") == "complete":
        result["case_status"] = "incomplete"
        for field in case_data.get("contract_fields", []):
            if field.casefold().replace("-", "_") in ("status", "case_status", "completion_status"):
                result[field] = result["case_status"]
    result["summary"] = {
        "checks_passed": sum(item.get("result") == "pass" for item in checks),
        "checks_failed": sum(item.get("result") == "fail" for item in checks),
        "critical_failures": [item.get("check") for item in critical_failures],
    }
    write_json(out / "verification.json", {"checks": checks, "summary": result["summary"]})
    write_result(out, result)

    _update_run_log(out, {
        "review_seconds": round(time.monotonic() - started, 3),
        "reviewed_at_utc": _utc_now(),
        "independent_audit_status": audit.get("status"),
    })

    print(json.dumps({
        "stage": "review",
        "case_id": case_data.get("case_id"),
        "case_status": result.get("case_status"),
        "visual_review": review_record["status"],
        "independent_audit": audit.get("status"),
        "critical_failures": result["summary"]["critical_failures"],
        "failed_checks": _compact_failures(result.get("verification", [])),
    }, ensure_ascii=False))
    return 0 if result.get("case_status") == "complete" else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("prepare", "build", "review"):
        p = sub.add_parser(name)
        p.add_argument("--case", required=True, help="Path to case.json")
        p.add_argument("--out", required=True, help="Output directory (e.g. /app/output)")
        p.add_argument("--work", required=True, help="Working directory (e.g. /app/work)")
        p.add_argument("--template", help="Optional explicit target template PPTX path")
        p.add_argument("--starting", help="Optional explicit starting deck PPTX path")
        if name in ("build", "review"):
            p.add_argument("--pages", help="Path to curated pages.json (default: <work>/pages.json)")
            p.add_argument("--contract-values", help="Optional path to contract_values.json")
        if name == "review":
            p.add_argument("--review-note", default="", help="Summary of visual inspection performed")
            p.add_argument("--issues", action="append", default=[], help="Unresolved defect(s) found during inspection")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "prepare":
        return cmd_prepare(args)
    if args.command == "build":
        return cmd_build(args)
    if args.command == "review":
        return cmd_review(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
