# Synthetic interface example

This example demonstrates input discovery, real master/layout inheritance, source-slide import, evidence checks, PDF/PNG export and result generation. It is **not** a formal test case, scientific claim, prepared answer or benchmark result.

Run from the Skill root:

```bash
python3 examples/make_demo.py
```

The script uses a temporary directory and prints its path. It creates `target_template.pptx`, `starting_deck.pptx`, `synthetic_source.md`, `case.json` and `task.md`, then runs:

```bash
python3 run.py prepare --case <tmp>/input/case.json --out <tmp>/output --work <tmp>/work
python3 run.py build --case <tmp>/input/case.json --out <tmp>/output --work <tmp>/work --pages <tmp>/work/pages.json
```

The automatic example intentionally stops with visual review pending. Open every `<tmp>/output/page-XX.png` and the saved notes/placeholders. Only after that inspection, finalize:

```bash
python3 run.py review --case <tmp>/input/case.json --out <tmp>/output --work <tmp>/work \
  --review-note "Opened every synthetic example page and native notes; no unresolved issue"
```

Review also performs a fresh-source and independent-rerender audit. To rerun that audit without rebuilding, use `python3 audit.py --case <tmp>/input/case.json --out <tmp>/output`; the template is rediscovered from the case, and a nonzero exit identifies a critical failure.

The six-page source and all numeric values are synthetic interface fixtures. No output from this example belongs in the submitted Skill directory.
