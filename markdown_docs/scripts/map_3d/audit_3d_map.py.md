# `scripts/map_3d/audit_3d_map.py`

## High-Level Purpose

**Architectural audit of the 3D map** — validates the generated local
`docs/nodes.csv` + `docs/links.csv` (produced by `generate_3d_map.py`) against
architectural invariants:

- every node has a label and a resolvable path
- no orphan links (source/target both exist as nodes)
- layer assignments are sane (known layer names only)
- duplicate labels are reported (ambiguous nodes break the visualisation)

The map outputs are gitignored and not committed (owner, 2026-12-18, d-0234). Build
them locally first, then audit (or point at a temp build with `--output-dir`):

```
python scripts/map_3d/generate_3d_map.py
python scripts/map_3d/audit_3d_map.py
python scripts/map_3d/audit_3d_map.py --output-dir /tmp/tancat-map
```

## Module Metadata

- **Lines:** ~180
- **Imports:** `argparse`, `csv`, `os`, `sys`, `collections`
- **Spec:** companion to `generate_3d_map.py` — keeps the Cosmograph dataset
  trustworthy
- **Maintained:** 2026-12-18 (`--output-dir` and missing-map guidance; generated outputs untracked)

## Public API

No importable API — run as a script. Internally loads `nodes.csv` and
`links.csv` from `docs/` (or from `--output-dir`), prints a report, and exits
non-zero with the generator command if the local map has not been built yet.

## Design Notes

- Pure CSV audit — no browser, no graph library; the local 3D map stays
  auditable without the product app.
- Dead nodes print **how many links still point at them, and of what type**
  instead of a line count (d-0234). The recorded count described a file that no
  longer exists; the link count says whether the stale entry needs fixing or can
  be dropped.
- The map data (`docs/nodes.csv`, `docs/links.csv`,
  `scripts/3d_map_data.json`) is **not committed**; a clean checkout has none
  until `scripts/map_3d/generate_3d_map.py` is run locally (the outputs are
  gitignored).

## Public API Additions

Refreshed 2026-10-02: public symbols present in the source and not listed above.

- `normalize` (function): `normalize(label: str) -> str | None` - Try to find a matching node label.
- `BASE` (constant): `BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.a...`
