"""Real LibreOffice/Poppler export and preview validation."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .caseio import write_json
from .sources import run_command


def export_deck(deck_path: str | Path, out_dir: str | Path) -> dict[str, Any]:
    deck = Path(deck_path)
    out = Path(out_dir)
    report: dict[str, Any] = {"events": [], "pdf": None, "previews": [], "fonts": [],
                             "page_count": 0, "errors": [], "pdf_text_pages": [], "pdf_visible_text_pages": [],
                             "deck_sha256": hashlib.sha256(deck.read_bytes()).hexdigest() if deck.is_file() else None}
    office = shutil.which("libreoffice") or shutil.which("soffice")
    if not office:
        report["errors"].append("LibreOffice/soffice unavailable; no PDF or fake preview was generated")
    else:
        pdf = out / (deck.stem + ".pdf")
        if pdf.is_file():
            pdf.unlink()
        with tempfile.TemporaryDirectory(prefix="ppt-lo-profile-") as profile:
            profile_uri = Path(profile).resolve().as_uri()
            command = [office, "--headless", "-env:UserInstallation=" + profile_uri, "--convert-to", "pdf", "--outdir", str(out), str(deck)]
            result = run_command(command, timeout=120)
            report["events"].append({"stage": "pptx-to-pdf", "returncode": result["returncode"], "duration_sec": result["duration_sec"], "stderr": result["stderr"][-2000:], "stdout": result["stdout"][-1000:]})
        pdf = out / (deck.stem + ".pdf")
        if result["returncode"] != 0 or not pdf.is_file() or pdf.stat().st_size < 500:
            report["errors"].append("LibreOffice did not produce a valid deck.pdf")
        else:
            report["pdf"] = pdf.name
    if report["pdf"]:
        pdf = out / report["pdf"]
        if shutil.which("pdfinfo"):
            result = run_command(["pdfinfo", str(pdf)], timeout=30)
            report["events"].append({"stage": "pdfinfo", "returncode": result["returncode"], "duration_sec": result["duration_sec"], "stderr": result["stderr"][-1000:]})
            match = re.search(r"^Pages:\s+(\d+)", result["stdout"], re.MULTILINE)
            if match:
                report["page_count"] = int(match.group(1))
            match = re.search(r"^Page size:\s+([^\n]+)", result["stdout"], re.MULTILINE)
            if match:
                report["page_size"] = match.group(1).strip()
        if shutil.which("pdffonts"):
            result = run_command(["pdffonts", str(pdf)], timeout=30)
            report["events"].append({"stage": "pdffonts", "returncode": result["returncode"], "duration_sec": result["duration_sec"], "stderr": result["stderr"][-1000:]})
            lines = [line for line in result["stdout"].splitlines() if line.strip()]
            report["fonts"] = lines[:100]
            report["font_embedding_checked"] = result["returncode"] == 0
        if shutil.which("pdftotext"):
            text_result = run_command(["pdftotext", "-layout", str(pdf), "-"], timeout=30)
            report["events"].append({"stage": "pdf-text-roundtrip", "returncode": text_result["returncode"],
                                     "duration_sec": text_result["duration_sec"], "stderr": text_result["stderr"][-1000:]})
            if text_result["returncode"] == 0:
                report["pdf_text_pages"] = text_result["stdout"].split("\f")
                if report["pdf_text_pages"] and not report["pdf_text_pages"][-1].strip():
                    report["pdf_text_pages"].pop()
        if shutil.which("pdftohtml"):
            visible_result = run_command(["pdftohtml", "-xml", "-stdout", str(pdf)], timeout=30)
            report["events"].append({"stage": "pdf-visible-text", "returncode": visible_result["returncode"],
                                     "duration_sec": visible_result["duration_sec"], "stderr": visible_result["stderr"][-1000:]})
            if visible_result["returncode"] == 0:
                try:
                    visible_root = ET.fromstring(visible_result["stdout"])
                    report["pdf_visible_text_pages"] = ["\n".join("".join(node.itertext()) for node in page.findall("text"))
                                                       for page in visible_root.findall("page")]
                except ET.ParseError as exc:
                    report["errors"].append({"stage": "pdf-visible-text", "message": str(exc)})
        renderer = shutil.which("pdftoppm")
        if not renderer:
            report["errors"].append("pdftoppm unavailable; real PDF retained but per-page PNG previews were not generated")
        else:
            # Remove only prior generated page-N.png files before rendering, so
            # a second export cannot mix stale and current preview numbering.
            for stale in out.iterdir():
                if stale.is_file() and re.fullmatch(r"page-\d+\.png", stale.name):
                    stale.unlink()
            with tempfile.TemporaryDirectory(prefix="ppt-page-renders-") as render_dir:
                result = run_command([renderer, "-png", "-r", "110", str(pdf), str(Path(render_dir) / "page")], timeout=150)
                generated = sorted(Path(render_dir).glob("page-*.png"), key=lambda path: int(re.search(r"(\d+)$", path.stem).group(1)) if re.search(r"(\d+)$", path.stem) else 0)
                if result["returncode"] == 0:
                    for index, source in enumerate(generated, 1):
                        target = out / ("page-%02d.png" % index)
                        shutil.copyfile(source, target)
                        report["previews"].append({"file": target.name, "bytes": target.stat().st_size, "dimensions": png_dimensions(target)})
            report["events"].append({"stage": "pdf-to-png", "returncode": result["returncode"], "duration_sec": result["duration_sec"], "stderr": result["stderr"][-2000:]})
            if result["returncode"] != 0 or not report["previews"]:
                report["errors"].append("pdftoppm did not produce page previews")
    write_json(out / "export_report.json", report)
    return report


def png_dimensions(path: str | Path) -> list[int] | None:
    try:
        with open(path, "rb") as handle:
            header = handle.read(24)
        if header[:8] == b"\x89PNG\r\n\x1a\n" and header[12:16] == b"IHDR":
            return [int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")]
    except OSError:
        pass
    return None
