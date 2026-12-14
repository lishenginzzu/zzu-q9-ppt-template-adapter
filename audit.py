#!/usr/bin/env python3
"""Standalone independent audit: python3 audit.py --case case.json --out output [--template target.pptx]."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from lib.caseio import choose_presentations, load_case
from lib.independent import run_independent_audit


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--work")
    parser.add_argument("--template")
    args = parser.parse_args()
    case_data = load_case(args.case)
    out = Path(args.out).resolve()
    work = Path(args.work).resolve() if args.work else out.parent / (out.name + "_audit_work")
    template = args.template
    if not template:
        template, _ = choose_presentations(case_data.get("materials", []), case_data.get("task_text", ""))
    report = run_independent_audit(case_data, out, work, template)
    print(json.dumps({"case_id": case_data.get("case_id"), "status": report["status"],
                      "critical_failures": report.get("critical_failures", []),
                      "audit": str(out / "independent_audit.json")}, ensure_ascii=False))
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
