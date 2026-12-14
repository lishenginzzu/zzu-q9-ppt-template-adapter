#!/usr/bin/env python3
"""Create and run a clearly synthetic template-adaptation interface example."""
from __future__ import annotations

import json
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lib.ooxml import build_deck, minimal_base  # noqa: E402


def png(path: Path, width: int = 160, height: int = 90) -> None:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + bytes([0, 114, 178] * width) for _ in range(height))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
                     chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def main() -> None:
    root = Path(tempfile.mkdtemp(prefix="q9-synthetic-template-demo-"))
    inputs = root / "input"
    inputs.mkdir()
    source = inputs / "synthetic_source.md"
    source.write_text((ROOT / "examples" / "synthetic_source.md").read_text(encoding="utf-8"), encoding="utf-8")
    target = inputs / "target_template.pptx"
    minimal_base(target)
    # Distinguish the target theme from the starting deck without embedding a binary fixture.
    with zipfile.ZipFile(target) as archive:
        parts = {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}
    for name, data in list(parts.items()):
        if name.startswith("ppt/theme/"):
            parts[name] = data.replace(b"4472C4", b"0072B2")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    image = root / "synthetic-pixel-fixture.png"
    png(image)
    pages = [
        {"id": "p01", "role": "title", "title": "Synthetic template adaptation example", "body": [],
         "claim": "Synthetic template adaptation example", "notes": "Introduce the interface fixture and state that it contains no research finding.",
         "seconds": 60, "evidence": [{"source": str(source), "page": 1, "quote": "The synthetic example asks whether a template adapter can preserve a six-slide narrative while changing the master."}]},
        {"id": "p02", "role": "question", "title": "Research question and scope", "body": ["Preserve a six-slide narrative while changing the master; report no scientific finding."],
         "claim": "The fixture tests narrative preservation only", "notes": "Clarify the mechanical question and explicitly exclude scientific interpretation.",
         "seconds": 60, "evidence": [{"source": str(source), "page": 1, "quote": "The synthetic example asks whether a template adapter can preserve a six-slide narrative while changing the master. The example reports no scientific finding."}]},
        {"id": "p03", "role": "method", "title": "Methods and editable object mapping", "body": ["Import editable text and one 160 by 90 pixel test image; bind slides to target layouts."],
         "claim": "The fixture imports editable objects", "notes": "Point to the object-mapping operation and explain that the image dimensions only describe the fixture.",
         "seconds": 60, "evidence": [{"source": str(source), "page": 1, "quote": "The fixture imports editable text and one 160 by 90 pixel test image, then binds each slide to a target layout. The numbers 160 and 90 describe only the synthetic image dimensions."}]},
        {"id": "p04", "role": "result", "title": "Results: six-slide interface check", "body": ["Expected interface output: 6 slides with a 6 minute timing allocation."],
         "claim": "Six slides exercise the interface checks", "notes": "Distinguish expected fixture counts from measured scientific or benchmark performance.",
         "seconds": 60, "evidence": [{"source": str(source), "page": 1, "quote": "In this fixture, the expected output contains 6 slides and a 6 minute timing allocation. These values test interface checks and are not performance measurements."}], "visual": {"path": str(image)}},
        {"id": "p05", "role": "limitation", "title": "Limitations of the fixture", "body": ["Animations, SmartArt, embedded third-party objects and scientific correctness are outside this test."],
         "claim": "The fixture has a narrow verification boundary", "notes": "State the untested behaviors before drawing any conclusion about general presentation quality.",
         "seconds": 60, "evidence": [{"source": str(source), "page": 1, "quote": "The fixture does not test animations, SmartArt, embedded third-party objects or scientific correctness. It cannot establish real presentation quality."}]},
        {"id": "p06", "role": "conclusion", "title": "Conclusion and verification boundary", "body": ["The example demonstrates file mechanics and evidence mapping only; all content is synthetic."],
         "claim": "Only interface mechanics are demonstrated", "notes": "Close by repeating the synthetic status and identifying the final visual review as a separate required step.",
         "seconds": 60, "evidence": [{"source": str(source), "page": 1, "quote": "The example demonstrates only repeatable file mechanics and evidence mapping. All content is synthetic and must not be cited as research."}]},
    ]
    starting = inputs / "starting_deck.pptx"
    build_deck(str(target), pages, {"p04": str(image)}, starting, work_dir=str(root))
    case = {"case_id": "synthetic-template-demo", "title": "Synthetic template adaptation",
            "slide_count": 6, "duration_seconds": 360,
            "template": "target_template.pptx", "starting_deck": "starting_deck.pptx", "source": "synthetic_source.md",
            "output_contract": {"type": "object", "required": ["editable_deck", "layout_map", "evidence", "slide_count", "verification"],
                                "properties": {"editable_deck": {"type": "string", "description": "PPTX file path"},
                                               "layout_map": {"type": "string", "description": "Layout mapping file path"},
                                               "evidence": {"type": "array"}, "slide_count": {"type": "integer"},
                                               "verification": {"type": "array"}}}}
    (inputs / "case.json").write_text(json.dumps(case, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (inputs / "task.md").write_text("Exactly 6 slides in exactly 6 minutes. Apply target_template.pptx to starting_deck.pptx; retain synthetic evidence and native notes.\n", encoding="utf-8")
    out, work = root / "output", root / "work"
    common = ["--case", str(inputs / "case.json"), "--out", str(out), "--work", str(work)]
    subprocess.run([sys.executable, str(ROOT / "run.py"), "prepare", *common], check=True)
    subprocess.run([sys.executable, str(ROOT / "run.py"), "build", *common, "--pages", str(work / "pages.json")], check=True)
    print(json.dumps({"example": "synthetic only", "directory": str(root), "result": json.loads((out / "result.json").read_text(encoding="utf-8"))["case_status"],
                      "next": "Open every final PNG and native notes, then run review as documented in examples/README.md."}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
