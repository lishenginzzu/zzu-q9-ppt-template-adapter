"""Independent, recomputed audit of a completed presentation output directory."""
from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

from .caseio import read_json, write_json
from .evidence import norm, verify_page_evidence
from .exporter import export_deck
from .ooxml import inspect_deck
from .sources import extract_materials, run_command
from .template import inspect_template
from .verify import _geometry_audit, _native_parts_audit, _template_preserved


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _check(checks: list[dict[str, Any]], name: str, passed: bool, detail: Any, critical: bool = True) -> None:
    checks.append({"check": name, "result": "pass" if passed else "fail", "detail": detail, "critical": critical})


def _visible_pdf_text(pdf: Path) -> tuple[list[str], Any]:
    if not shutil.which("pdftohtml"):
        return [], "pdftohtml unavailable"
    result = run_command(["pdftohtml", "-xml", "-stdout", str(pdf)], timeout=40)
    if result["returncode"] != 0:
        return [], result["stderr"][-1000:]
    try:
        root = ET.fromstring(result["stdout"])
        return ["\n".join("".join(node.itertext()) for node in page.findall("text")) for page in root.findall("page")], None
    except ET.ParseError as exc:
        return [], str(exc)


def _pdf_info(pdf: Path) -> tuple[int | None, Any]:
    result = run_command(["pdfinfo", str(pdf)], timeout=25)
    if result["returncode"] != 0:
        return None, result["stderr"][-1000:]
    for line in result["stdout"].splitlines():
        if line.startswith("Pages:"):
            try:
                return int(line.split(":", 1)[1].strip()), None
            except ValueError:
                pass
    return None, "Pages field missing"


def _pixel_comparisons(delivered: list[dict[str, Any]], rerendered: list[dict[str, Any]], out: Path,
                       render_dir: Path) -> tuple[list[dict[str, Any]], str | None]:
    try:
        from PIL import Image, ImageChops, ImageStat
    except ImportError:
        return [], "Pillow unavailable; visible-text and page-geometry audits ran, but no pixel comparison was claimed"
    metrics = []
    for index, (left, right) in enumerate(zip(delivered, rerendered), 1):
        first_path, second_path = out / left["file"], render_dir / right["file"]
        try:
            with Image.open(first_path) as first_image, Image.open(second_path) as second_image:
                first = first_image.convert("RGB")
                second = second_image.convert("RGB")
                if first.size != second.size:
                    metrics.append({"page": index, "status": "fail", "reason": "dimensions differ",
                                    "delivered": first.size, "rerendered": second.size})
                    continue
                difference = ImageChops.difference(first, second)
                mean = sum(ImageStat.Stat(difference).mean) / 3
                # Count pixels whose maximum channel difference exceeds 16 without a full Python pixel loop.
                red, green, blue = difference.split()
                maximum = ImageChops.lighter(ImageChops.lighter(red, green), blue)
                mask = maximum.point(lambda value: 255 if value > 16 else 0)
                changed = mask.histogram()[255]
                ratio = changed / max(1, first.size[0] * first.size[1])
                metrics.append({"page": index, "delivered_png_sha256": _sha256(first_path),
                                "rerendered_png_sha256": _sha256(second_path),
                                "mean_absolute_channel_error": round(mean, 6),
                                "changed_pixels_over_16_ratio": round(ratio, 8),
                                "dimensions": list(first.size),
                                "status": "pass" if mean <= 2.0 and ratio <= 0.01 else "fail"})
        except (OSError, ValueError) as exc:
            metrics.append({"page": index, "status": "fail", "reason": str(exc)})
    return metrics, None


def run_independent_audit(case_data: dict[str, Any], out_dir: str | Path, work_dir: str | Path,
                          template_path: str | None) -> dict[str, Any]:
    out, work = Path(out_dir), Path(work_dir)
    audit_work = work / "independent_audit"
    evidence_work = audit_work / "fresh_sources"
    evidence_out = audit_work / "source_records"
    render_dir = audit_work / "rerendered"
    for directory in (evidence_work, evidence_out, render_dir):
        directory.mkdir(parents=True, exist_ok=True)
    deck = out / "deck.pptx"
    delivered_pdf = out / "deck.pdf"
    document = read_json(out / "pages.json", {"pages": []})
    result = read_json(out / "result.json", {})
    delivered_export = read_json(out / "export_report.json", {})
    review = read_json(out / "visual_review.json", {})
    layout_map = read_json(out / "layout_map.json", {})
    checks: list[dict[str, Any]] = []
    deck_hash = _sha256(deck)
    _check(checks, "editable PPTX and delivered PDF exist", deck.is_file() and delivered_pdf.is_file(),
           {"pptx": deck.is_file(), "pdf": delivered_pdf.is_file(), "deck_sha256": deck_hash})
    if not deck.is_file():
        report = {"status": "fail", "checks": checks, "timestamp_utc": datetime.now(timezone.utc).isoformat()}
        write_json(out / "independent_audit.json", report)
        return report
    actual = inspect_deck(deck)
    template_info = inspect_template(template_path) if template_path else {"layouts": [], "masters": []}
    with zipfile.ZipFile(deck) as archive:
        _check(checks, "PPTX ZIP integrity", archive.testzip() is None, archive.testzip())
        autofit = [slide["part"] for slide in actual["slides"]
                   if b"normAutofit" in archive.read(slide["part"]) or b"spAutoFit" in archive.read(slide["part"])]
        _check(checks, "no automatic text compression", not autofit, autofit)
        build = {"slides": layout_map.get("slides") or [{"slide": slide["number"], "layout_part": slide.get("layout_part"),
                                                         "layout_fallbacks": []} for slide in actual["slides"]]}
        geometry, geometry_failures = _geometry_audit(actual, build, template_info, document, archive)
        _check(checks, "recomputed layout relationships and 2 px furniture consistency", not geometry_failures, geometry_failures)
        native_ok, native_detail = _native_parts_audit(build, deck)
        _check(checks, "recorded native-object source hashes match final payloads", native_ok, native_detail)
    _check(checks, "slide order/count matches pages and request",
           len(actual["slides"]) == len(document.get("pages", [])) and
           (case_data.get("requested_slide_count") in (None, len(actual["slides"]))),
           {"pptx": len(actual["slides"]), "pages": len(document.get("pages", [])),
            "requested": case_data.get("requested_slide_count")})
    _check(checks, "real slide-layout relationship and native notes on every slide",
           all(slide.get("layout_part") and slide.get("notes", "").strip() for slide in actual["slides"]),
           [slide["number"] for slide in actual["slides"] if not slide.get("layout_part") or not slide.get("notes", "").strip()])
    preserved, preservation_detail = _template_preserved(template_path, str(deck))
    _check(checks, "target master/layout/theme parts remain byte-identical", preserved, preservation_detail,
           critical=template_path is not None)
    # Re-extract the actual sources rather than trusting a previous evidence.json.
    source_index, source_missing = extract_materials(case_data.get("materials", []), evidence_work, evidence_out)
    _, evidence_checks = verify_page_evidence(document, source_index)
    failed_evidence = [item for item in evidence_checks if item["result"] == "fail"]
    _check(checks, "fresh source extraction supports page evidence and numeric provenance", not failed_evidence and not source_missing,
           {"failed_checks": failed_evidence, "missing": source_missing})
    # Re-render the final PPTX without modifying the delivered artifacts.
    rerender = export_deck(deck, render_dir)
    delivered_pages, delivered_info_error = _pdf_info(delivered_pdf)
    rerendered_pages, rerendered_info_error = _pdf_info(render_dir / "deck.pdf")
    _check(checks, "independent rerender produces the same PDF page count",
           delivered_pages is not None and delivered_pages == rerendered_pages == len(actual["slides"]),
           {"delivered": delivered_pages, "rerendered": rerendered_pages, "pptx": len(actual["slides"]),
            "delivered_error": delivered_info_error, "rerendered_error": rerendered_info_error})
    delivered_visible, delivered_visible_error = _visible_pdf_text(delivered_pdf)
    rerendered_visible = rerender.get("pdf_visible_text_pages", [])
    text_equal = bool(delivered_visible) and len(delivered_visible) == len(rerendered_visible) and all(
        norm(left) == norm(right) for left, right in zip(delivered_visible, rerendered_visible))
    _check(checks, "visible PDF text reproduces on independent rerender", text_equal,
           {"delivered_pages": len(delivered_visible), "rerendered_pages": len(rerendered_visible),
            "error": delivered_visible_error})
    pixel_metrics, pixel_note = _pixel_comparisons(delivered_export.get("previews", []), rerender.get("previews", []), out, render_dir)
    if pixel_metrics:
        _check(checks, "independent rerender reproduces every delivered PNG",
               len(pixel_metrics) == len(actual["slides"]) and all(item.get("status") == "pass" for item in pixel_metrics), pixel_metrics)
    else:
        _check(checks, "independent PNG pixel comparison", True, pixel_note, critical=False)
    _check(checks, "visual review binds the current deck and export",
           review.get("status") == "pass" and review.get("all_pages_opened") is True and
           review.get("deck_sha256") == deck_hash == delivered_export.get("deck_sha256") and
           len(review.get("pages", [])) == len(actual["slides"]) and not review.get("unresolved_issues"),
           {"review_deck_sha256": review.get("deck_sha256"), "actual_deck_sha256": deck_hash,
            "export_deck_sha256": delivered_export.get("deck_sha256")})
    missing_contract = []
    for field in case_data.get("required_fields", []):
        if result.get(field) in (None, "", [], {}):
            missing_contract.append(field)
    _check(checks, "result mirrors case_id and all required contract values",
           result.get("case_id") == case_data.get("case_id") and not missing_contract,
           {"case_id": result.get("case_id"), "expected_case_id": case_data.get("case_id"), "missing": missing_contract})
    failed = [item for item in checks if item["result"] == "fail" and item.get("critical", True)]
    report = {"status": "pass" if not failed else "fail",
              "timestamp_utc": datetime.now(timezone.utc).isoformat(),
              "method": "Fresh source extraction and evidence verification; recomputed OOXML relationships/hashes; independent PPTX→PDF→PNG rerender and visible-text/pixel comparison.",
              "case_id": case_data.get("case_id"), "deck_sha256": deck_hash,
              "delivered_pdf_sha256": _sha256(delivered_pdf), "rerendered_pdf_sha256": _sha256(render_dir / "deck.pdf"),
              "pixel_comparison": pixel_metrics, "geometry": geometry,
              "checks": checks, "critical_failures": [item["check"] for item in failed],
              "rerender_errors": rerender.get("errors", [])}
    write_json(out / "independent_audit.json", report)
    return report
