---
name: sourcebound-template-adapter
description: Use when applying an academic PPT/PPTX template or master to a paper or actual starting deck (学术PPT模板/母版/版式适配), with editable slides, fixed audience/time/page limits, source evidence, notes, PDF/PNG rendering and reproducible layout checks. Not for building a presentation from scratch when no template or starting deck must be honored.
---

# Source-bound template adaptation

## Workflow
1. Handle **one case only**. Read `/input/case.json`, `/input/task.md`, actual attachments and `output_contract`; exact keys, filenames, audience, duration, slide count and edit scope override examples. Work in `/app/work`, deliver in `/app/output`.
2. Run `python3 /skills/weekly-skill/run.py prepare --case /input/case.json --out /app/output --work /app/work`. Do not install packages or call external APIs. Read `probe.json`, `brief.json`, `source_digest.md`, cited full extracted pages, `template_map.json`, `layout_map.json`, `starting_deck.json`, `pages.json` paper linkage and visual candidates.
3. Rewrite `/app/work/pages.json` following `schema/pages.schema.json`. Strictly match the required output language, audience, slide order/count and exact `seconds` budget from `task.md`/`case.json`. Cover research question, methods, contribution-specific results, stated limitations and conclusion; one bounded claim and at most five concise bullets per page. Do not paste whole paper paragraphs or keep generic fallback titles.
4. Every substantive page needs exact `{source,page|slide|row|field,quote}` evidence copied contiguously from that locator. Starting-deck research-material links are ranked candidates: verify their context and replace weak lexical matches; starting-deck-only mappings remain explicit. Every displayed or spoken scientific number, unit, comparison and figure/table label must occur in matched evidence; preserve sign, precision, conditions and uncertainty. Notes add emphasis/transition/scope rather than repeating bullets or introducing facts.
5. For an actual starting slide retain `source_slide`. Use `content_mode:"keep"` for unchanged science; use `"edit"` when changing final title/body, and `slots` for exact target-placeholder idx replacements. Choose diverse, role-appropriate real target layouts from `layout_map.json` (cover/section/two-content/figure/content) by `mXlY`, exact name/part or `[master_index,layout_index]`. Unchanged scientific objects are imported, not rasterized; never paste whole-slide screenshots.
6. Use only real source visuals: PDF `{source,page,bbox:[left,top,right,bottom]}` with normalized coordinates, or deck `{source,slide,image}`. Inspect the source-page preview/caption first. Place relevant figures on their claim pages; no synthetic data, fake figures or decorative substitutes.
7. If automatic mapping cannot fill a declared contract field, write `/app/work/contract_values.json` as `{"values":{"exact_key":verified_value}}`. Never guess unknown field semantics or leave blank placeholders.
8. Build/render once: `python3 /skills/weekly-skill/run.py build --case /input/case.json --out /app/output --work /app/work --pages /app/work/pages.json`. Read `failed_checks` in stdout directly; repair failed evidence, overflow, inheritance, geometry, content-roundtrip or export/font issues in one batch and rebuild only as needed.
9. Open **every final `page-XX.png`**, plus saved PPTX notes/placeholders; check clipping, tiny text, CJK/math glyphs (verify installed fonts in `probe.json`), image distortion, captions, citations, footer and numbering. Always finish by running `review` with `--review-note "pages checked; state scope"` (or `--issues "specific unresolved defect"`). Review freshly re-extracts sources, recomputes OOXML/hashes and independently rerenders the current PPTX for visible-text and available pixel comparison.
10. Inspect final `result.json`, `verification.json`, `independent_audit.json`, `page_report.json`, `geometry_report.json`, `template_integrity.json`, `content_diff.json` and `run_log.json`. Deliver the editable PPTX, PDF/PNGs and all contract-required files; `complete` is valid only after all critical checks, visual review and independent audit pass.

## Validation
- Result root mirrors every original contract key plus `case_id`; parse and case status are independent, required values are nonempty, and missing items are explicit.
- Supplied master/layout/theme parts remain byte-identical; every slide has a real layout relationship, target placeholder mapping, native notes and an editable `slidenum` field.
- Mapped title/body placeholders inherit theme geometry/fonts/colors unless a necessary visual reflow is explicitly recorded. Titles, footers and page numbers differ by at most **2 px at 110 dpi**; missing placeholders use recorded, consistent editable fallbacks.
- No `normAutofit`/`spAutoFit`; fit uses at most four 1-pt reductions above role-specific floors, then requires shortening rather than silent truncation.
- Quotes/locators and same-page numeric provenance pass; keep-mode source science and imported media/chart payload hashes remain unchanged.
- Final PPTX reopens with planned text/notes; PDF page count/titles match, every PNG is nonblank, picture aspect ratios are preserved, and its deck hash matches the visual review. Independent rerender reproduces PDF visible text and, when Pillow is available, every PNG within the recorded pixel thresholds.

## Failure modes
| Symptom | Required action |
|---|---|
| Missing/unreadable source, template or contract | Record `missing_information`; use `blocked`, never fabricate |
| Sparse/scanned PDF | Inspect available source render/OCR; restrict claims and record uncertainty |
| Layout/placeholder absent | Select a real alternative or use the recorded editable fallback; do not hide the conflict |
| Text still overflows after four steps | Shorten or redistribute within the fixed count; never enable AutoFit |
| Ambiguous source crop/missing figure | Omit and record the gap; never synthesize one |
| Keep-mode content differs | Restore it or set `content_mode:"edit"` with evidence-backed final text |
| Export/font failure | Retain editable PPTX and exact error; remain incomplete |
| Unknown contract key | Supply a verified value in `contract_values.json`, else name the missing information |

## Budget
900 seconds and 64 model requests per case. Prepare once, curate once, build once; stop new work by 700 s and reserve at least 180 s for export, every-page inspection and review. Save honest partial artifacts early.
