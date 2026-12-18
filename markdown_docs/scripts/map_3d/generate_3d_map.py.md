# `scripts/map_3d/generate_3d_map.py`

## High-Level Purpose

**3D architecture map generator** — produces the local nodes/links dataset the
Cosmograph 3D graph visualizer consumes. The outputs are a developer aid and are
**gitignored, not committed** (owner, 2026-12-18, d-0234); build them on demand:

- `docs/nodes.csv` — every tracked project file as a node (label, layer/group,
  path), default gitignored location
- `docs/links.csv` — edges: import links (AST-extracted), proximity links
  (same-directory neighbours), and reference links (markdown_docs ↔ source)
- `scripts/3d_map_data.json` — the merged payload for `viewer.html`
- `scripts/3d_map_sizes.json` — line counts for the viewer's node sizing, also
  gitignored

With `--output-dir DIR`, all four files are written flat into DIR (`nodes.csv`,
`links.csv`, `3d_map_data.json`, `3d_map_sizes.json`) instead of the default
locations. The `LAYER_MAP` classifies files into architecture layers (interface /
orchestration / intelligence / context / refinement / output / utility); files
not mapped fall back to their directory convention. Kept current with the
module set — regenerate after adding/removing `src/` modules (nothing is staged or
committed):

```
python scripts/map_3d/generate_3d_map.py
python scripts/map_3d/generate_3d_map.py --output-dir /tmp/tancat-map
```

## Module Metadata

- **Lines:** ~680
- **Imports:** `argparse`, `ast`, `csv`, `json`, `os`, `sys`, `collections`
- **Spec:** architecture-visualization utility; the interactive alternative is
  `graphify-out/callflow.html` (graphify, Mermaid-based)
- **Maintained:** 2026-12-18 (generated outputs moved out of git; `--output-dir`
  supported for temp builds; earlier 2026-08-12 LAYER_MAP update)

## Public API

No importable API — run as a script. Key internal structures:

### `LAYER_MAP: dict[str, str]`
Path → layer group for every `src/` / `cli/` module. The groups mirror the
architecture: `interface` (Streamlit + CLI), `orchestration` (pipeline
wiring), `intelligence` (LLM, prompts, RAG, learning — incl. `flow_memory`),
`context` (scraping), `refinement` (resolution), `output` (evidence/reports),
`utility` (storage/settings/persistence).

### `ALL_FILES: set[str]`
Every project file discovered by directory scan (git-tracked, filtered for
artifacts: `.xml`, `.lock`, logs, mock HTML).

### Output writers
- nodes: label, layer group, colour - **no line count** (d-0234)
- links: source → target with `link_type` (`import` | `proximity` |
  `references`)
- `3d_map_data.json`: `{nodes, links}` for Cosmograph, same rule - no `size`
- `3d_map_sizes.json`: the line counts, local and **gitignored**, rebuilt on every
  run and fetched by `viewer.html` so node size is drawn from the local tree.
  A fresh clone has no map or sidecar: run the generator first, then serve it;
  missing data shows the generation command rather than a broken page.

## Design Notes

- **Dynamic import extraction:** each `.py` file is parsed with `ast` to find
  real imports — links only exist where both endpoints are real files (dead
  links filtered).
- **Proximity links:** files in the same directory are linked so the graph
  shows neighbourhoods, not just imports.
- **markdown_docs proximity:** each doc references its source module, so the
  3D map shows the documentation layer connected to the code it documents.
- **Audit companion:** `scripts/map_3d/audit_3d_map.py` checks the generated
  CSV for architectural invariants (orphan nodes, layer sanity); pass
  `--output-dir` for a temp build.

## Public API Additions

Refreshed 2026-10-02: public symbols present in the source and not listed above.

- `normalize_label` (function): `normalize_label(label)` - Normalize a label to match a node format.
- `add_link` (function): `add_link(source, target, link_type)` - Add a link only if both source and target exist as nodes.
- `module_to_path` (function): `module_to_path(module_name: str) -> str` - Convert a Python module name to a file path. e.g. 'src.orchestrator' -> 'src/orchestrator.py' 'cli.config' -> 'cli/config.py'
- `extract_imports` (function): `extract_imports(filepath)` - Extract import module paths from a Python file using AST parsing.
- `SKIP_DIRS` (constant): `SKIP_DIRS = {'.venv', '__pycache__', 'node_modules', '.git', 'screens...`
- `ROOT_CONFIG_FILES` (constant): `ROOT_CONFIG_FILES = ['.clinerules', '.clineignore', '.dockerignore', '.gitign...`
- `DOC_REFS` (constant): `DOC_REFS = {'AGENTS.md': ['streamlit_app.py', 'cli/main.py', 'src/te...`
- `GROUP_COLORS` (constant): `GROUP_COLORS = {'interface': '#FF6B6B', 'orchestration': '#4ECDC4', 'int...`
- `NODES` (constant): `NODES = []`
- `LINKS` (constant): `LINKS = set()`
