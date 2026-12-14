# Source-Bound Academic PPT Template Adapter

A dependency-free (Python standard library) OOXML template adaptation and verification Skill for academic presentations. It adapts research papers or actual starting decks onto a supplied target PPTX template while preserving byte-identical slide masters, layouts, and themes, enforcing page-level source provenance, exporting real PDF/PNG previews, and running an independent recomputed audit.

## Directory Layout

- `SKILL.md`: Agent-facing Skill specification (YAML frontmatter, workflow, validation rules, failure modes, budget).
- `SUBMISSION.md`: Competition submission overview (好任务 / 好作品 / 好效果).
- `run.py`: Single-case CLI entry point (`prepare` → `build` → `review`).
- `audit.py`: Standalone independent audit CLI (re-extracts sources, recomputes OOXML/geometry/hashes, and independently re-renders PDF/PNG).
- `check_pack.py`: Mechanical preflight checker for the Skill submission tree.
- `lib/`: Modular standard-library implementation (`ooxml.py`, `adapt.py`, `template.py`, `caseio.py`, `sources.py`, `content.py`, `evidence.py`, `exporter.py`, `verify.py`, `result.py`, `independent.py`).
- `schema/`: JSON schemas for `case.json`, `pages.json`, and `result.json`.
- `templates/rules.json`: Explicit geometry (2 px at 110 dpi), text-fit (no AutoFit, max 4 × 1 pt reductions), image contain, evidence, and export thresholds.
- `examples/`: Clearly labeled synthetic interface test (`make_demo.py`, `synthetic_source.md`, `README.md`).

## Requirements & Environment

- **Core PPTX adaptation & verification**: Python 3.10+ standard library only (`zipfile`, `xml.etree.ElementTree`, `hashlib`, `json`, `re`). No third-party Python packages are required to read, adapt, or write OOXML decks.
- **Real PDF/PNG rendering & text/font audit** (external tools probed at runtime into `probe.json`):
  - `libreoffice` / `soffice` (headless PPTX → PDF with isolated user profile)
  - Poppler utilities: `pdftoppm`, `pdfinfo`, `pdffonts`, `pdftotext`, `pdftohtml`
  - Optional: `fc-list` (CJK font inventory), `Pillow` (`PIL`) for pixel-level independent rerender diffing.
- When any external rendering tool is unavailable, the Skill never fabricates PDF/PNG previews; it retains the editable `deck.pptx`, records exact errors in `export_report.json` / `uncertainty`, and keeps `case_status` honest (`incomplete`).

## Usage Workflow (One Case Per Run)

### 1. Prepare
Inspects the environment (including `environment/resources.yaml` if present), extracts source materials, inspects the target template master/layout/theme structure and optional starting deck, generates a draft `pages.json`, and saves an honest initial `result.json`:

```bash
python3 /skills/weekly-skill/run.py prepare \
  --case /input/case.json \
  --out /app/output \
  --work /app/work
```

### 2. Curate
The Agent reads `brief.json`, `source_digest.md`, `template_map.json`, `layout_map.json`, `starting_deck.json`, and `pages.json`, then rewrites `/app/work/pages.json` (conforming to `schema/pages.schema.json`) with verified verbatim quotes, exact locators, speaker notes, timing allocation, and real source visuals. If the case `output_contract` declares custom fields that cannot be auto-mapped, provide verified values in `/app/work/contract_values.json` as `{"values": {"exact_key": value}}`.

### 3. Build & Export
Imports starting slides (or generates new slides) onto the byte-identical target template package, maps placeholders with AutoFit disabled, checks evidence and numeric provenance, exports `deck.pdf` and `page-XX.png`, and writes cross-artifact verification reports:

```bash
python3 /skills/weekly-skill/run.py build \
  --case /input/case.json \
  --out /app/output \
  --work /app/work \
  --pages /app/work/pages.json
```

### 4. Visual Inspection & Independent Review
Open **every** rendered `page-XX.png` and inspect native notes/placeholders, then finalize:

```bash
python3 /skills/weekly-skill/run.py review \
  --case /input/case.json \
  --out /app/output \
  --work /app/work \
  --review-note "Opened every final page PNG and native notes; checked layout, CJK glyphs, figures and citations"
```

If unresolved defects remain, pass `--issues "description"` instead of claiming pass. To re-run the independent audit standalone without rebuilding:

```bash
python3 /skills/weekly-skill/audit.py --case /input/case.json --out /app/output
```

## Key Outputs (`/app/output`)

- `deck.pptx`: Editable presentation inheriting target template masters, layouts, and themes.
- `deck.pdf` and `page-01.png` ... `page-NN.png`: Real LibreOffice/Poppler rendered previews.
- `result.json`: Mirrors every original `output_contract` key plus `case_id`, `parse`, `case_status`, `verification`, `missing_information`, and `uncertainty`.
- Audit & replay artifacts: `pages.json`, `outline.json`, `evidence.json`, `layout_map.json`, `template.json`, `template_integrity.json`, `geometry_report.json`, `preservation.json`, `content_diff.json`, `citation_audit.json`, `page_report.json`, `page_gold.json`, `export_report.json`, `visual_review.json`, `independent_audit.json`, `verification.json`, `change_log.json`, `run_log.json`.

## Limitations & Failure Handling

- Does not synthesize charts, fake figures, or fabricate missing source data; missing inputs or unmappable required contract keys result in `blocked` / `incomplete` with explicit `missing_information`.
- Complex SmartArt, slide animations, macros, and embedded third-party OLE objects are not semantically edited; unchanged scientific media/charts are preserved via OPC part import with SHA-256 hash verification.
- Scanned or image-only PDFs without extractable text layers require visual inspection / OCR and explicit uncertainty disclosure.

## Synthetic Interface Example & Self-Check

See [examples/README.md](examples/README.md) for running the clearly synthetic interface fixture (`python3 examples/make_demo.py`). Run mechanical submission-tree preflight with:

```bash
python3 check_pack.py .
```
