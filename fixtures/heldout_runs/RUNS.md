# RUNS.md - every recorded eval leg, in one table

One row per leg. The row is an **index, not a source**: each number here is copied from the file
that owns it, and the row names that file. If a row and its owner disagree, the owner is right.

**The other register.** The front door's `~\.clowder\RUNS.md` holds the group ids,
step ids and evidence paths for these same runs, and never a score.

**Why this file exists.** The store's own tests (`tests/test_eval_runs_store.py`) name three homes
for a run's numbers - the `eval_runs` database, the `fixtures/heldout_runs/` directories, and "a
hand-written `RUNS.md`". The first two existed. This file did not; it was created 2026-12-08 (t-1643)
from the per-run `README.md` files and the cells in `scripts/eval/known_gate_scores.json`, so the
third home exists and a reader has one place to start. Nothing was re-measured to build it.

Two numbers are never mixed here: **113** is the dataset before `eval-005` gained a criterion, **114**
is today's. A row states its own denominator.

## Full-mode legs (the model in the loop: `--mode full --regenerate`)

| run directory | leg | model | RAG | gate 1 | gate 2 | wall clock | owner of the number |
|---|---|---|---|---|---|---|---|
| `2026-10-31/leg1_rag_on_bundled` | full 113 | Qwen3.8-27B, b11871 Vulkan | on, bundled | 102/113 = 90.3% | 0 | ~42 min | `known_gate_scores.json` -> `full_mode_2026_10_31.cells.rag_on_bundled` |
| `2026-10-31/leg2_rag_off_bundled` | full 113 | Qwen3.8-27B | off (`RAG_ENABLED=0`) | 101/113 = 89.4% | 0 | ~42 min | `...cells.rag_off_bundled` |
| `2026-10-31/leg3_rag_on_empty` | full 113 | Qwen3.8-27B | on, empty store | 101/113 = 89.4% | 0 | ~42 min | `...cells.rag_on_empty` |
| `2026-10-31/leg4_rag_off_empty` | full 113 | Qwen3.8-27B | off, empty store | 101/113 = 89.4% | 0 | ~42 min | `...cells.rag_off_empty` |
| `2026-11-04/leg1_rag_on_bundled` | full 114 | Qwen3.8-27B, commit `d61bca7` | on, bundled | 102/114 = 89.5% | 4 | ~42 min | `2026-11-04/README.md` (no cell in the record: the run is not comparable with the 113 runs - `eval-005` gained a criterion between the commits) |
| `2026-11-04/leg2_rag_off_bundled` | full 114 | Qwen3.8-27B | off | 102/114 = 89.5% | 5 | ~42 min | `2026-11-04/README.md` |
| `2026-11-04/leg3_rag_on_empty` | full 114 | Qwen3.8-27B | on, empty store | 103/114 = 90.4% | 3 | ~42 min | `2026-11-04/README.md` |
| `2026-11-04/leg4_rag_off_empty` | full 114 | Qwen3.8-27B | off, empty store | 102/114 = 89.5% | 4 | ~42 min | `2026-11-04/README.md` |
| `2026-12-08-qwen4-moe-ragon` | full 114 | **Qwen4-35B-A3B** MoE, b13072 ROCm, graphs off, n-gram table on host | **on, embedder verified loaded** | **96/114 = 84.2%** | **4** | **39 min 28 s** | `known_gate_scores.json` -> `full_mode_2026_12_08_qwen4.cells.rag_on_bundled` |
| `2026-12-08-qwen4-moe` | full 114 | Qwen4-35B-A3B, same server | **on in the switch, but retrieval failed on all 9 stories** (embedder never loaded) | 95/114 = 83.3% | 5 | 40 min 02 s | `...cells.rag_off_bundled` - kept only as the RAG companion of the row above |

Read the last two rows together: same model, same server, same sampling, 37 repo commits apart,
and the only intended difference is whether retrieval worked. RAG was worth **+1 placeholder and
one fewer hollow pass**; the record's `what_the_pair_shows` carries the per-story detail.

## Static / resolver legs (no model, no browser, no generated tests)

| run directory | mode | split | result | owner of the number |
|---|---|---|---|---|
| `2026-11-05` (resolver, held-out) | static `--heldout` | held-out 30 of 114 | 20/30 = 66.7% | headline of `known_gate_scores.json`; also `static_leg_2026_11_05` |
| `2026-10-30` (resolver) | static | held-out 30 / full 113 | 12/30 with pack, 12/30 without; full 113: 48 with pack, 39 without | `static_leg_2026_10_30.cells` |
| `2026-10-12`, `2026-10-13`, `2026-10-15`, `2026-10-16`, `2026-10-24` | exploratory runs | (holds out 113/114-era datasets) | their README is their record | each directory's `README.md` - not restated here |

The held-out 30 is **not a gate**: it is a static regression check ("no worse than the recorded
12/30") reviewed as a pre-launch check. The gate is the full dataset in full `--regenerate` mode.

## E2E product-path legs (`--mode e2e`; manual / pre-release)

These are buyer-product-path legs recorded in the same `eval_runs` store, in a named
`repeat_group`. Their denominator is today's 114-placeholder dataset, and the static 90% gate
does not apply. A valid e2e baseline needs a complete dataset, 3 fresh repeats and matching
settings (see `docs/eval.md`). Evidence for the row below is kept outside the repo (fresh
product packs are 204 MB and are not committed re-score input); the row names the path.

| date / repeat_group | evidence directory | model, seed, settings | dataset | conditions | gate 1 (resolution) | gate 2 (false positives) | tests gen / exec / passed / failed / skipped | wall clock | owner of the number |
|---|---|---|---|---|---|---|---|---|---|
| 2026-12-18 / `e2e-2026-12-18-baseline` | `code/_reports/extracts/t-2103-e2e-baseline/` (`e2e-evidence/r1..r3`, `fresh-packs/r1..r3`, `run_results.sqlite`, `e2e-compare.txt`) | Qwen3.8-27B GGUF, llama.cpp `b13368-7b923e60a`, one model configuration repeated 3 times at temperature 0.0 (server default seed) on main `484ff34d`; e2e product path; RAG defaults (eval-005 `bundled+lv_docs:114 golden + 130 docs`, others `bundled:114 golden + 35 docs`) | 9 stories, 62 conditions, 114 placeholders (`9:f618e7b1155f`); all 27 story-runs `ok` | 62/62 (100.0%) every repeat | 90/114 (78.9%) every repeat | 7 (11.3%) every repeat | 62 / 62 / median 48 (46..48) / median 2 (2..4) / 12; 0 errors | ~28-29 min per repeat (1686.15-1730.30 s wall sum); median gen 1047.50 s, exec 608.86 s; 1h25m40s overall | `code/_reports/t-2103-e2e-baseline.md`; `e2e-compare` self-compare exit 0 (`COMPARABLE: same dataset 9:f618e7b1155f of 114 placeholders`, no regressions) |
| 2026-12-23 / `e2e-2026-12-23-baseline` | `code/_reports/extracts/t-2182-e2e-rebaseline/` (`e2e-evidence/r1..r3`, `fresh-packs/r1..r3`, `run_results.sqlite`, `e2e-compare-vs-*.txt`) | Qwen3.8-27B GGUF, llama.cpp `b13368-7b923e60a`, one model configuration repeated 3 times at temperature 0.0 (server default seed) on main `f0e9b625`; e2e product path; RAG defaults (eval-005 `bundled+lv_docs:99 golden + 130 docs`, others `bundled:99 golden + 35 docs`) | 9 stories, 62 conditions, 114 placeholders (`9:f618e7b1155f`); all 27 story-runs `ok` | 62/62 (100.0%) every repeat | 102/114 (89.5%) every repeat | 7 (11.3%) median (7..8) | 62 / 62 / median 48 (48..49) / median 14 (13..14) / 0; 0 errors | ~30 min per repeat (median gen 1124.65 s, exec 689.47 s); 1h34m28s overall | `code/_reports/t-2182-e2e-rebaseline.md`; `e2e-compare` against both earlier legs exits 6 (NOT COMPARABLE: `server_defaults`; also `rag_store` vs 2026-12-18) |

Both e2e baseline rows name `bundled+lv_docs` for eval-005. That corpus was the
third-party LV= documents; the owner removed it from the public tree on 2026-12-31 (see
`docs/eval.md`, RAG preparation), so the store strings record the corpus of the day and
cannot be reproduced from this tree.

The 2026-12-18 row above is kept as history but is stale: it predates the j-0484
journey/assertion fixes, the known-data value rule and the bundled golden dedup. The
current baseline is the 2026-12-23 row. (The 2026-12-18 leg's only repeat variation was
eval-002's test outcomes from a site ad overlay; it was a self-compare validity check, not
a delta against an earlier baseline.)

The separate **staging UAT** leg (`opencode-go` / `deepseek-v4.1-flash`, one repeat,
small `eval-007` trigger or all 9 stories weekly/release) has its configuration and
pending baseline fixture at `fixtures/heldout_runs/2026-12-24-staging-uat/`. It is not a
measured row here until a human reviews a full dispatch and records it; no paid call was
made when the route was added (2026-12-24).

## How to read a row, and what a row must carry

A full-mode row is worth nothing without its settings. For every leg above the settings live in
that directory's `launch-settings.json` (written by the leg) and, where the leg is a recorded cell,
the cell's `server` block in `known_gate_scores.json`. For the 2026-12-08 pair that means, at
minimum: build, backend, ctx, KV types, flash-attn, MTP settings, `GGML_CUDA_DISABLE_GRAPHS=1`, and
the placement of `per_layer_token_embd.weight` on the CPU.

A leg that changed those settings is a **new row**, never an edit of an old one - in particular a
future Qwen4 run with the 20B n-gram table in VRAM (after the BIOS split change) is a different
cell, not a correction of the 2026-12-08 one.
