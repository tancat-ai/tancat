# RUNS.md - every recorded eval leg, in one table

One row per leg. The row is an **index, not a source**: each number here is copied from the file
that owns it, and the row names that file. If a row and its owner disagree, the owner is right.

**The other register.** The front door's `C:\Users\l_a_c\.clowder\RUNS.md` holds the group ids,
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

## How to read a row, and what a row must carry

A full-mode row is worth nothing without its settings. For every leg above the settings live in
that directory's `launch-settings.json` (written by the leg) and, where the leg is a recorded cell,
the cell's `server` block in `known_gate_scores.json`. For the 2026-12-08 pair that means, at
minimum: build, backend, ctx, KV types, flash-attn, MTP settings, `GGML_CUDA_DISABLE_GRAPHS=1`, and
the placement of `per_layer_token_embd.weight` on the CPU.

A leg that changed those settings is a **new row**, never an edit of an old one - in particular a
future Qwen4 run with the 20B n-gram table in VRAM (after the BIOS split change) is a different
cell, not a correction of the 2026-12-08 one.
