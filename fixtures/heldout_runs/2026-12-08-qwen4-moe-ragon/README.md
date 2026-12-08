# Full-mode run evidence: 2026-12-08, Qwen4-35B-A3B with RAG working (second leg)

The leg that replaces the first one. **Same model, same server, same settings - RAG on, with the
embedder actually loading.** Denominator: **114 placeholders**, all 9 story files, full
`--regenerate` (model in the loop).

## Why a second leg exists

The first leg (`fixtures/heldout_runs/2026-12-08-qwen4-moe`, gate 1 95/114) is not comparable, for
two reasons that were ours and not the model's:

1. **RAG was off.** The harness logged `RAG retrieval failed - degrading to no patterns` on all
   nine stories: it ran under an interpreter where `import torch.distributed` failed, so the
   embedder never loaded (`src/rag_store.py:239`). The 95/114 is a no-patterns number.
2. **The harness ran 37 commits behind** `origin/main` (local `450e9950` against `03611c19`).

This leg fixes both: it ran from the repo's own interpreter (`.venv\Scripts\python.exe`, torch
2.15.0+cpu) on `03611c19`, and the embedder was verified before the run
(`SentenceTransformerEmbedder()` -> `all-MiniLM-L6-v2@384`, `embed()` returns a 384-dim unit
vector). The run's own log carries **no** "degrading to no patterns" line, and the RAG store is
visibly queried (`golden pattern ... skipped: curated for site X but this run's scope is Y`).

## The two legs against each other

| leg | RAG | repo commit | gate 1 (114) | gate 2 | wall clock |
|---|---|---|---|---|---|
| `2026-12-08-qwen4-moe` | **off** (retrieval failed) | `450e9950` | 95/114 = 83.3% | 5 | 40 min 02 s |
| `2026-12-08-qwen4-moe-ragon` | **on** | `03611c19` | **96/114 = 84.2%** | **4** | 39 min 28 s |

**What RAG was worth: +1 placeholder, and one fewer hollow pass.**

| story | RAG off | RAG on | delta |
|---|---|---|---|
| eval-001 saucedemo | 17/20 | **19/20** | **+2** |
| eval-002 automationexercise | 7/8 | 7/8 | 0 |
| eval-003 demoqa | 5/8 | 5/8 | 0 |
| eval-004 theinternet | 5/7 | 5/7 | 0 |
| eval-005 lv_insurance | 18/25 | 17/25 | **-1** |
| eval-006 ecommerce_mock | 14/16 | 14/16 | 0 |
| eval-007 banking_mock | 13/13 | 13/13 | 0 |
| eval-008 banking_mock | 13/13 | 13/13 | 0 |
| eval-010 ambiguous_mock | 3/4 | 3/4 | 0 |
| **total** | 95/114 | **96/114** | **+1** |

Eight of nine stories are unchanged to the placeholder. The whole of RAG's effect sits in
eval-001 (+2: `Finish` and `Thank You page` stop being answered with `#login-button` and a URL
assertion) and eval-005 (-1). Its gate-2 effect is one fewer false positive on eval-001.

That is the same size of effect the 27B legs recorded (RAG worth +1 placeholder in full mode),
which is worth saying but not worth leaning on: one leg pair, one model, and `eval-001`'s two
placeholders move in one direction while `eval-005`'s one moves in the other.

## Settings - the same server, unchanged

`launch-settings.json` holds the full list. Headlines: build **b13072-ad10e73c0**, ROCm,
Qwen4-35B-A3B-UD-Q4_K_XL (both shards), ctx **131072**, KV **q8_0/q8_0**, flash-attn on, MTP on,
`per_layer_token_embd.weight` on the **CPU**, **`GGML_CUDA_DISABLE_GRAPHS=1`** (with HIP graphs on
this build kills the server on multi-turn traffic, 2/2 in the speed leg). temperature 0.0 and
thinking off are pinned by the client. The server was not restarted between the two legs.

## The result

```
Stories evaluated: 9      Total placeholders: 114     Correct resolutions: 96
Resolution accuracy: 84.2%

ASSERT verification (gate 2):
  by element (golden) 25 | by element (pipeline verdict) 5 | by page arrival 2 | unverified 5

Tests executed: 58, passed: 41 (70.7% of the tests that ran, 9 checks skipped for want of evidence)
False positives: 4 (6.9%)     Skeleton completeness: 100%     Mean generation: 78.5s
Wall clock: 18:49:18 -> 19:28:46 = 39 min 28 s
```

Per story: eval-001 19/20 (1 false pos), eval-002 7/8, eval-003 5/8 (1), eval-004 5/7,
eval-005 17/25 (**killed at the per-file clock, 738.2 s against 730 s - 6 ran, all 6 failed,
4 not run**), eval-006 14/16 (1), eval-007 13/13, eval-008 13/13, eval-010 3/4 (1).

## Why 18 placeholders were lost - still locator collapse

From `results.json` (`matched: false`), 18 misses:

1. **One locator reused for different criteria - 9 of 18.** `#addressLine1` answers four different
   fields on eval-005 (`postcode`, `scheme`, `ncdYears`, `overnightLocation`); `#registeredKeeper`
   answers two different clicks (the Car Insurance card and the Look Up button); `h1.text-center`
   answers all three of eval-003's misses.
2. **A page-arrival assertion where the criterion asks about an element - 3 of 18**: eval-001
   `backpack item in cart` (`[data-test="remove-sauce-labs-backpack"]`), eval-004
   `alert demonstration header` and `result message text`.
3. **Nothing resolved - 2 of 18**: eval-002 `product name and price`, eval-010 `quantity`.
4. **Single wrong picks - 4 of 18**: eval-005 `last name` -> `#dob`, `quote reference number` ->
   `#page-account`; eval-006 `#success-title` -> `#place-order`, `.text-center` ->
   `h4.cart_description`.

The two banking mock stories are 13/13 and 13/13 with no false positives, in this leg as in the
last. The failure mode is unchanged by RAG: the model reuses a locator it already committed to
earlier in the same story, and the loss concentrates on pages with many similar text inputs.

## What this leg exposed beyond the score

- **No context-length error, no 300 s per-test timeout**; the server stayed healthy for the whole
  39 minutes.
- **eval-005 is killed by the per-file clock for the third recorded time** (738.2 s against 730 s)
  and its kill state is carried in `results.json`, not laundered (`tests_kill_clock`,
  `tests_kill_elapsed_s`, `tests_not_run`). 4 of its tests never ran; its 25 placeholders still
  score 17/25.
- **9 checks skipped for want of evidence**, excluded from the pass rate.
- **Gate 2 at 4** - inside the 0-4 range recorded on the 27B legs.

## Compared with the 27B, for context only

The 27B's best full-mode cell is **102/114** (2026-11-04, leg 1, RAG on, gate 2 = 4). This leg is
**96/114 with gate 2 = 4**, so six placeholders behind, with the same hollow-pass count. Two
caveats before that is treated as a ranking: the 27B leg ran at a different repo commit
(`d61bca7`) with a different server build (`b11871`, Vulkan, no graphs flag), and this model runs
with HIP graphs disabled and its 20B n-gram table on the host. Neither is a quality variable on
its own, but neither leg is a clean control for the other.

## What is committed

`launch-settings.json`, `manifest.json`, `results.json`, `summary.txt`,
`verification_strength.json`, `emitted/`, `junit/`. Raw pytest output and the harness log are not
committed, per `fixtures/heldout_runs/README.md`; `rescore.py` needs neither.

`known_gate_scores.json` is untouched: recording a cell is the owner's call, not a step of a leg.
