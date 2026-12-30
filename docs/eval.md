# Evaluation: what we measure and how to run it

There are two different evaluation questions, and they need two different tools:

1. **Did a code change regress locator extraction or matching?** - the **static** eval.
   Fast, offline, deterministic; runs on every change in pre-commit/CI. It freezes
   scraped pages and captured generated code and compares locators with golden keys.
2. **What does a buyer actually get from story to executed tests?** - the **e2e**
   eval (`eval_harness.py run --mode e2e`). It runs the real product path with a real
   model, saves the buyer package and executes it with the product run service,
   then measures criteria coverage, fresh resolution accuracy, execution outcomes,
   false positives and time. It is manual / pre-release only for the local model;
   the bounded staging UAT leg runs in CI against the opencode-go cloud model
   (`deepseek-v4.1-flash`, one repeat, public mock/eval sites only).

The two numbers are not interchangeable. A static score says nothing about whether the
product's generated tests execute; an e2e score says nothing about a quick locator
regression.

## Modes at a glance

| Mode | Command | What it runs | Model/browser | Cadence |
|---|---|---|---|---|
| static | `run --mode static` | captured code vs golden keys | no / no | every change (CI) |
| resolver | `run --mode resolver` | resolution against frozen scraped pages | no / no | resolver/RAG changes |
| full | `run --mode full [--regenerate]` | captured code (or direct orchestrator) + pytest | optional / yes | milestones |
| e2e | `run --mode e2e` | product path: ui_pipeline -> package -> PipelineRunService -> pytest | yes / yes | manual, pre-release; weekly/trigger staging UAT in CI |
| parity | `parity_check.py` / `parity_gate.py --live` | surfaces/modes agree on one input | live leg: yes / yes | offline per PR; live pre-launch |

Parity is covered in `docs/parity.md`; parity holds inputs fixed and asks whether
surfaces agree. Evaluation asks whether a run is right. The static eval remains the
per-PR CI gate; do not replace it with e2e.

## What the e2e eval measures

The driver calls the same product functions the buyer's `tancat run` / UI call:

```
ui_pipeline.run_pipeline
  SpecAnalyzer -> reviewed conditions -> per-condition generation
  -> PipelineArtifactWriter package -> conftest/evidence tracker
  -> PipelineRunService.run_saved_test -> pytest + evidence sidecars + report/JUnit
```

Each story gets an isolated temporary HOME/APPDATA/LOCALAPPDATA/TMP, storage root and
workspace; real AppData and the real usage ledger are never touched. The model server
must already be running (the eval never starts/stops it) and its identity/props are
recorded.

Per story and aggregate, the mode records:

- `conditions_total` / `conditions_covered`: conditions from SpecAnalyzer, and how many
  have at least one generated test mapped to them by `condition_ref` (product test names
  such as `test_tc01_01_...` are mapped by the evidence marker/name, not a numeric-name
  regex).
- criteria per test: the condition -> test-name map, including conditions with no test.
- `tests_generated`: emitted test functions. The runner's collected/outcome total is
  recorded as `tests_collected` when the runner reported one (a parametrised test can
  differ from the emitted function count); `tests_count_source` says where it came from.
- fresh `resolution_accuracy`: golden placeholders matched by the fresh generated code,
  through the existing golden matcher (never captured code).
- `executed_total/passed/failed/skipped/errors`: outcomes from the product JUnit (or
  product run result when no JUnit), with the count source recorded.
- `false_positives`: the gate-2 rule against golden criteria - a criterion whose own
  test passed while its golden assertion was not matched/verified.
- `generation_duration_s`, `execution_duration_s`, `total_wall_s`.
- RAG preparation and retrieval: the measured `rag_store`, per-story prep counts and
  `doc_chunks_retrieved` / `doc_retrieved` for eval-005 (see RAG preparation below).
- verification split (golden/element, page arrival, unverified), plus explicit run-health
  statuses: `model_unavailable` (preflight model endpoint failed), `generation_error`
  (product generation failed), `package_missing` (no package directory or saved test
  path), `run_error` (executor failed or its outcome could not be read). These are
  recorded as statuses, never zero-valued results; a healthy story records `ok`.

## RAG preparation (customer defaults)

Each story runs in its own isolated store with fresh-customer RAG defaults forced on in
that environment (`RAG_ENABLED=1`, `RAG_GOLDEN=1`, `RAG_DOC_CHUNKS=1`, `RAG_LEARNED=1`,
`RAG_NEGATIVES=1`, `AI059_DISABLE_AUTO_LEARN=0`), so an outer shell override cannot change
the measured leg.

- **No-document customer (every story except eval-005):** the isolated store is seeded by
the product's own `ensure_bundled_seeded()` (the orchestrator's first-run seed): bundled
golden patterns plus the Playwright docs from `docs/rag_corpus/playwright/`. Nothing else
is ingested.
- **Document-fed customer (eval-005 / lv_insurance):** after the same bundled seed, the
LV documents in `docs/rag_corpus/lv_docs/` are ingested through the product's own
ingestion functions: Markdown via `src.rag_bundled.load_docs` (`chunk_markdown_file`) and
PDFs via `src.pdf_ingest.ingest_pdf_directory` (the functions `scripts/rag_ingest.py
--pdfs --docs` uses), added to the same isolated store with `RAGStore.add_docs`. No
network or OCR fallback is needed; the LV PDFs carry native text.

Counts are measured from the store after seeding/ingestion, not taken from flags. The
leg's `rag_store` column and `run_settings.rag_store` carry the actual value, e.g.
`bundled:<g> golden + <d> docs` for a no-document leg or
`bundled+lv_docs:<g> golden + <d> docs` for eval-005 (mixed legs group by store string with
their story ids). Per-story details live in `run_settings.rag_prep` and evidence
`e2e/<story>/rag.json`. A `--rag-store` passed on the command line is recorded only as
`rag_store_declared`, never as the measured value.

For retrieval, the isolated environment points the product's `AI059_RAG_DIAGNOSTICS_PATH`
at the story work dir's `rag_diagnostics.ndjson`. After generation the
leg records `doc_chunks_retrieved`, `doc_retrieved` (bool), `retrieval_calls` and
`diagnostics_available` per story in `run_settings.rag_prep`, `run_settings.rag_doc_retrieval`
and `run_settings.doc_chunks_retrieved`, plus `e2e/<story>/rag.json`. For eval-005 a zero
is recorded explicitly when no doc chunk was retrieved.

## Mock-site serving (:8781)

The e2e runner manages the localhost mock server the way full-mode `eval_runner.py`
does. Stories whose dataset `base_url` points at `localhost:8781` are mapped to a
served root: a declared `mock_dir` resolves against the repo root (`mock_sites/banking`,
`mock_sites/ambiguous`, ...), and legacy stories without one (eval-005) serve the repo
root so `/generated_tests/mock_insurance_site.html` resolves. Before a mock story's RAG
prep and product generation, the server is started on `:8781` for that story's
`mock_dir`; it stays up through test execution. When the next story needs a different
root it is stopped and restarted for that root; a story with no mock root (or the end
of the run) stops it. The server is in-process/daemon and serves only localhost; the
leg records `mock_port` and `story_mock_dirs` in `run_settings`. If the mock server
cannot start, that story records `generation_error` with a clear message rather than
silently scraping a dead port.

## Dataset, settings and repeatability

The dataset is the existing 9-story golden set in `scripts/eval/dataset/` (62 conditions,
114 placeholders at the time of writing; counts are read from files). `--dataset` and
`--story-filter` allow a single-story smoke. Localhost-mock stories use the existing
per-story mock server; live-site stories use the real site.

Model and run settings are stored on every leg: provider, model, model URL, temperature
sent (pinned to 0.0 in the isolated env), thinking mode, server identity/props, RAG store
state, git commit, dataset key/size, pytest timeout, product-path flags and any declared
`--settings-json`.

Because local-model output varies even at temperature 0.0, a baseline uses `--repeats 3`:
each repeat is a separate `run_group` (`<leg>-r1`, `-r2`, `-r3`) under one
`repeat_group`, with a fresh isolated storage/RAG seed per story. The repeat summary
prints median and min-max range; binary criteria that flip across repeats are recorded as
flaky rather than averaged away. `--repeats 1` is a smoke run, labelled as such.

## Recording and baseline

- Same SQLite store and same `eval_runs` + `eval_criteria` tables as the other modes.
  `mode='e2e'`, `pipeline='linear'`, `generation_mode='product-path'`, `pom_mode=0`.
  `eval_runs` adds `conditions_total`, `conditions_covered`, `tests_generated`,
  `tests_failed`, `tests_errors`, `execution_duration_s`; full per-story detail is in
  `raw_report`. `eval_criteria` is unchanged: one row per golden placeholder, with the
  outcome of its own executed test and the usual miss classes.
- `run_group` names one leg; `run_settings` records `repeat_group`, `repeat_index`,
  product flags and model/server settings. Evidence keeps the existing layout plus
  `e2e/<story>/conditions.json`, generation-time verdict snapshot, `rag.json` and outcome JSON;
  `write_run_evidence` gives `manifest.json`/`results.json`/`emitted/`/`junit/`.
- A **valid e2e baseline** is a complete dataset leg (all dataset stories present in every
  repeat, no failed/incomplete stories), at least 3 repeats, and matching dataset key,
  model (path/build/server defaults), temperature, thinking, RAG state, pom mode and
  pytest settings. It is stored as a named `repeat_group` in `eval_runs`; `RUNS.md`
  indexes recorded legs; there is no separate e2e score file. (The staging UAT drift
  baseline below is a separate one-repeat fixture, not this 3-repeat comparison
  baseline.)
- Compare with:
  `eval_harness.py e2e-compare <baseline-repeat-group> <candidate-repeat-group> --db <db>`.
  It prints median/range deltas and returns 6 when not comparable, 2 when a regression is
  flagged, 0 otherwise. A missing database on a fresh storage root returns 6 with a
  NOT COMPARABLE message and is never created by the compare command. Regressions are: a criterion that passed in every baseline repeat
  failing now, a new false positive, or criteria coverage/tests generated below the
  baseline minimum. The static 90% target is not inherited.

### Recorded e2e baseline (2026-12-18)

The repo's first recorded e2e baseline is repeat-group `e2e-2026-12-18-baseline`, run on
main `484ff34d` (2026-12-18) with Qwen3.8-27B GGUF (llama.cpp build `b13368-7b923e60a`) at
127.0.0.1:8080. It is one model configuration repeated 3 times at temperature 0.0
(server default seed): three fresh repeats
(`e2e-2026-12-18-baseline-r1`..`r3`), all 9 stories / 62 conditions / 114 placeholders,
and all 27 story-runs are `e2e_status: ok`. Every repeat: 62/62 conditions covered,
90/114 placeholders correct (78.9%), 62 tests generated and executed, 12 skipped, 0
errors, and 7 false positives (11.3%). Tests passed median 48 (range 46..48), failed
median 2 (range 2..4); the only repeat-to-repeat variation was eval-002's test outcomes
from a site ad overlay. Median generation time 1047.50 s and execution time 608.86 s;
about 28-29 min wall per repeat (1686.15-1730.30 s wall sum), 1h25m40s overall. RAG:
eval-005 was `bundled+lv_docs:114 golden + 130 docs` with 9 doc chunks retrieved; every
other story was `bundled:114 golden + 35 docs` with 0. `e2e-compare
e2e-2026-12-18-baseline e2e-2026-12-18-baseline` returned 0 (`COMPARABLE: same dataset
9:f618e7b1155f of 114 placeholders`, no regressions) - a validity/self-compare check,
not a delta against an earlier baseline.

Per-story baseline (identical across all three repeats unless noted; all `e2e_status: ok`):

| Story | Tests gen/exec | Placeholders | Passed/Failed/Skipped | False positives |
|---|---|---|---|---|
| eval-001 saucedemo | 6 / 6 | 18/20 (90.0%) | 5 / 0 / 1 | 1 |
| eval-002 automationexercise | 6 / 6 | 6/8 (75.0%) | r1 3/3/0; r2-r3 5/1/0 | 1 |
| eval-003 demoqa | 6 / 6 | 6/8 (75.0%) | 5 / 1 / 0 | 2 |
| eval-004 theinternet | 5 / 5 | 6/7 (85.7%) | 5 / 0 / 0 | 1 |
| eval-005 lv_insurance | 10 / 10 | 10/25 (40.0%) | 0 / 0 / 10 (all 10 skipped) | 0 |
| eval-006 ecommerce_mock | 8 / 8 | 15/16 (93.8%) | 7 / 0 / 1 | 2 |
| eval-007 banking_mock | 8 / 8 | 13/13 (100.0%) | 8 / 0 / 0 | 0 |
| eval-008 banking_mock | 9 / 9 | 12/13 (92.3%) | 9 / 0 / 0 | 0 |
| eval-010 ambiguous_mock | 4 / 4 | 4/4 (100.0%) | 4 / 0 / 0 | 0 |

The row is indexed in `fixtures/heldout_runs/RUNS.md`, the repo's one table of recorded
eval legs: an e2e baseline is a recorded eval leg, not a separate score store, so its
summary row belongs there. The detailed e2e baseline record lives here because these
metrics (conditions, tests, false positives, RAG retrieval) are not the static/full gate
cells `known_gate_scores.json` holds. Evidence is kept outside the repo at
`code/_reports/extracts/t-2103-e2e-baseline/` (`e2e-evidence/r1..r3`,
`fresh-packs/r1..r3`, `run_results.sqlite`, `e2e-compare.txt`); the full run report is
`code/_reports/t-2103-e2e-baseline.md`. It is not committed as a
`fixtures/heldout_runs/<date>/` directory because the fresh product packs are 204 MB and
reproducing it needs the local model.

### Recorded e2e baseline (2026-12-23)

The current baseline is repeat-group `e2e-2026-12-23-baseline`, run on main `f0e9b625`
(2026-12-23) with Qwen3.8-27B GGUF (llama.cpp build `b13368-7b923e60a`) at 127.0.0.1:8080,
one model configuration repeated 3 times at temperature 0.0 (server default seed). All 9
stories / 62 conditions / 114 placeholders ran in every repeat and all 27 story-runs are
`e2e_status: ok`. Every repeat: 62/62 conditions covered, 102/114 placeholders correct
(89.5%), 62 tests generated and executed, 0 skipped, 0 errors, and 7 false positives
(11.3%; 8 in r3). Tests passed median 48 (48..49), failed median 14 (13..14). Median
generation 1124.65 s and execution 689.47 s; 1h34m28s overall. RAG: eval-005
`bundled+lv_docs:99 golden + 130 docs`, every other story `bundled:99 golden + 35 docs`
(the deduplicated bundled pack).

Per-story baseline (identical across all three repeats unless noted; all `e2e_status: ok`):

| Story | Tests gen/exec | Placeholders | Passed/Failed/Skipped | False positives |
|---|---|---|---|---|
| eval-001 saucedemo | 6 / 6 | 19/20 (95.0%) | 6 / 0 / 0 | 1 |
| eval-002 automationexercise | 6 / 6 | 6/8 (75.0%) | r1-r2 4/2/0; r3 5/1/0 | r1-r2 1; r3 2 |
| eval-003 demoqa | 6 / 6 | 6/8 (75.0%) | 3 / 3 / 0 | 2 |
| eval-004 theinternet | 5 / 5 | 6/7 (85.7%) | 5 / 0 / 0 | 1 |
| eval-005 lv_insurance | 10 / 10 | 22/25 (88.0%) | 1 / 9 / 0 | 0 |
| eval-006 ecommerce_mock | 8 / 8 | 14/16 (87.5%) | 8 / 0 / 0 | 2 |
| eval-007 banking_mock | 8 / 8 | 13/13 (100.0%) | 8 / 0 / 0 | 0 |
| eval-008 banking_mock | 9 / 9 | 12/13 (92.3%) | 9 / 0 / 0 | 0 |
| eval-010 ambiguous_mock | 4 / 4 | 4/4 (100.0%) | 4 / 0 / 0 | 0 |

Both `e2e-compare` attempts against earlier legs exit 6: `rag_store` differs from
2026-12-18 (bundled goldens deduplicated 114 -> 99) and `server_defaults` differs by the
`/props` media-marker session nonce. The 2026-12-18 record above stays as history; read it
as superseded.

Known worse story: eval-003's name-field checks now assert the typed value
(`assert_value('#firstName', 'John')`) and fail with `got ''` - the fill does not stick
there (defect **d-0374**). The 2026-12-18 leg only checked visibility, so the lower passed
count is a more truthful check, not a lost feature; the fix is tracked by d-0374.

### Staging UAT leg (opencode-go / deepseek-v4.1-flash)

The staging UAT route is `.github/workflows/staging-uat.yml`. It uses the
`opencode-go` gateway with the cost-efficient `deepseek-v4.1-flash` model for a
weekly and release-candidate look at the product path, instead of the local 27B.
It targets only `scripts/eval/dataset` (public mock/eval sites), never customer
data, and runs one repeat.

- Triggers: `workflow_dispatch` with `mode=smoke` (default) or `mode=full`; a
  weekly `schedule` (Monday 06:00 UTC) runs `full`; a pull request from this
  repository carrying the `uat` label runs `smoke`. Pull requests from forks skip
  the job safely because they have no OIDC trust for this repository.
- One model variable: workflow env `STAGING_UAT_MODEL: deepseek-v4.1-flash` and
  `STAGING_UAT_MODEL_URL: https://opencode.ai/inference/go/openai/v1` (the
  `STAGING_UAT_PROVIDER` is `opencode-go`). The model name is not repeated in
  the steps.
- Authentication: GitHub OIDC, not a stored API key. The workflow has
  `id-token: write` (plus `contents: read`) and reads repository secret
  `OPENCODE_CLIENT_ID` (encrypted and masked by GitHub) for the OpenCode OAuth
  client id; if the secret is empty the step fails with a plain setup message.
  The client id comes from the OpenCode Console service-account OIDC setup
  (`OpenCode Console > API > Service accounts > Tancat CI`). It requests a GitHub
  OIDC token with audience `https://opencode.ai/console`, exchanges it at
  `https://opencode.ai/console/auth/oauth/token` (`grant_type=urn:ietf:params:oauth:grant-type:token-exchange`,
  `subject_token_type=urn:ietf:params:oauth:token-type:jwt`), masks the
  short-lived access token with `::add-mask::`, and exports it as
  `OPENCODE_GO_API_KEY` through `GITHUB_ENV` for the check and eval steps. The
  access token is never printed or stored as a repository secret. The OIDC
  exchange itself, the `.access_token` response field, and using that token
  against the Go endpoint are unverified live until the first workflow dispatch;
  configure the OpenCode Console service account and set repository secret
  `OPENCODE_CLIENT_ID` before dispatch. The command
  `scripts/eval/staging_uat.py check-secret` confirms the exported env is
  present; `run` fails if it is missing.
- Bounds: one repeat (`--repeats 1`), `smoke` runs only `eval-007` (1 story), and
  `full` runs all 9 stories. The script caps wall time at 600 s for `smoke` and
  2700 s for `full`; the workflow bounds the eval step at 45 min and the job at
  60 min.

The wrapper `scripts/eval/staging_uat.py run` launches the existing product-path
eval with the same provider settings the product uses:

```
python scripts/eval/eval_harness.py run --mode e2e \
  --provider opencode-go --model deepseek-v4.1-flash \
  --model-url https://opencode.ai/inference/go/openai/v1 \
  --repeats 1 --run-group <leg> --db <db> \
  --evidence-dir <dir> [--story-filter eval-007]
```

The e2e preflight sends the bearer key and the product's `x-opencode-client` and
`x-opencode-session` headers, so listing models and the run use the same
authentication. The model leg's baseline fixture is
`fixtures/heldout_runs/2026-12-24-staging-uat/baseline.json` with its
configuration record in `fixtures/heldout_runs/2026-12-24-staging-uat/README.md`.
When this route was added on 2026-12-24 no paid model call was made, so the
fixture is marked `baseline_status: pending`; that is configuration, not a
score.

**Recording a baseline (human, after looking).** Dispatch `mode=full` once the
OpenCode Console service-account OIDC setup is in place and repository secret
`OPENCODE_CLIENT_ID` is set, review the report and evidence, then commit the
recorded fixture:

```
python scripts/eval/staging_uat.py record-baseline \
  --run-dir <evidence-dir> \
  --out fixtures/heldout_runs/2026-12-24-staging-uat/baseline.json \
  --mode full
```

The fixture stores model, endpoint, commit, dataset key, overall metrics and
per-story metrics. Do not record a baseline from a broken run.

**Drift classification.** `scripts/eval/staging_uat.py drift --run-dir <dir>
--baseline <fixture> --mode full` (also run automatically by `run`) compares the
run with the fixture:

| Result | Exit | Meaning |
|---|---|---|
| `match` | 0 | same code, model and metrics |
| `possible_model_update` | 0 | same code and model name, score metrics differ; flagged clearly, build stays green |
| `baseline_pending` | 0 | healthy first run with no recorded baseline yet; prints the record command |
| `code_changed` | 0 | baseline and candidate commits differ; not a clean model-only comparison |
| `broken` | 2 | crash/incomplete story, missed condition, test-error increase, or false-positive jump (baseline + 1 tolerance) |
| `not_comparable` | 6 | model, endpoint, provider or dataset changed |

Score variation alone never fails the build. A crash, missed condition or
false-pass jump does. The `smoke` run compares only `eval-007` against its
per-story baseline row; `full` compares all 9 stories.

**Pre/post comparison with no code change.** Compare the recorded baseline with
a fresh run on the same commit, or compare two full legs recorded on the same
commit:

```
# same checkout before and after the provider updates the model
python scripts/eval/eval_harness.py run --mode e2e --provider opencode-go \
  --model deepseek-v4.1-flash --model-url https://opencode.ai/inference/go/openai/v1 \
  --repeats 1 --run-group staging-uat-pre --repeat-group staging-uat-pre \
  --db scratch/staging_uat.sqlite --evidence-dir scratch/staging_uat/pre
python scripts/eval/eval_harness.py run --mode e2e --provider opencode-go \
  --model deepseek-v4.1-flash --model-url https://opencode.ai/inference/go/openai/v1 \
  --repeats 1 --run-group staging-uat-post --repeat-group staging-uat-post \
  --db scratch/staging_uat.sqlite --evidence-dir scratch/staging_uat/post
python scripts/eval/eval_harness.py e2e-compare staging-uat-pre staging-uat-post \
  --db scratch/staging_uat.sqlite --expected-repeats 1 --expected-stories 9
python scripts/eval/staging_uat.py drift --run-dir scratch/staging_uat/post \
  --baseline fixtures/heldout_runs/2026-12-24-staging-uat/baseline.json --mode full
```

**If opencode-go changes the model name or endpoint.** Update the single
workflow env variable (`STAGING_UAT_MODEL` or `STAGING_UAT_MODEL_URL`), run one
healthy `mode=full` dispatch, and record a new baseline fixture with
`record-baseline`. The old baseline is reported `not_comparable` (model or
endpoint changed), so the two model legs are not mixed. A model update under the
same name is detected as `possible_model_update`; compare the same commit before
and after before recording the new baseline.

## Running e2e manually

```bash
# start the local model server first; e.g. llama.cpp on 127.0.0.1:8080
python scripts/eval/eval_harness.py run --mode e2e \
  --dataset scripts/eval/dataset --run-group e2e-2026-12-18-r1 \
  --repeat-group e2e-2026-12-18 --repeats 3 \
  --provider openai-local --model-url http://127.0.0.1:8080/v1 --model <served-model> \
  --evidence-dir scratch/eval_e2e/2026-12-18 \
  --settings-json launch-settings.json

# smoke one story first (known t-2077/t-2078 failures should show as failures)
python scripts/eval/eval_harness.py run --mode e2e --story-filter eval-002 \
  --run-group e2e-smoke --repeats 1 --model-url http://127.0.0.1:8080/v1

python scripts/eval/eval_harness.py e2e-compare e2e-2026-12-18 e2e-2026-12-19
```

Do not run the local-model e2e in the per-change gate or on every PR. It needs the
real local model (~36GB VRAM for the 27B model), a browser, and live-site access; a
full 9-story pass is roughly 30-60 minutes and 3 repeats 1.5-3 hours (measured seeds:
eval-002 ~3.2 min for 6 conditions; eval-005 generation ~205s). The bounded staging
UAT route above is the only CI e2e leg (cloud model, one repeat, public mock/eval
sites). Static mode remains the per-change gate.

## Pre-release rerun pack (PACK)

Manual before a release. The full pass needs a real browser and local model; never run it
against the owner's real `%LOCALAPPDATA%\TanCat` or `Documents\TanCat`. Use a temporary
HOME / LOCALAPPDATA / APPDATA / TEMP and storage root. Every step runs the same operation a
second time and expects one truthful current state: no crash, no lost passing test, no
duplicate row or file, and a meter count equal to the number of executions.

1. **Package rerun** - generate one e2e story, then run `tancat run-tests <package>` twice.
   Run `tancat run-tests <package> --test <one test>`, then full again, then
   `tancat run-tests <package> --test <name that matches nothing>`. Check: no
   `sqlite3.IntegrityError`; the full result is still there after the subset and no-match
   calls; the usage meter counts every execution (on a Free install
   `tancat licence status` shows the free run count); package report, manifest, `run.json`
   and SQLite agree; `report/junit.xml` is from the latest execution; no stale sidecar and
   no orphan screenshot remains.
2. **UI and self-heal** - fail one test, fix it, then click Run & Fix, Re-run Failed Only
   and Self-Heal Failed Tests, repeating each. Check the table, package report, manifest,
   SQLite row and meter all show the full suite, not only the rerun subset; a no-op heal
   does not change run counts.
3. **Exports and bundles** - write CSV, NDJSON, JUnit, HTML and JSON reports, export a
   clean suite (POM and flat), and bundle evidence twice to the same destination. Check the
   second write exits 0, the files are valid and overwritten cleanly, the export ledger
   follows the agreed repeat policy, and a failed write records no export.
4. **RAG and licence** - run `python scripts/rag_ingest.py --pdfs --docs` twice and
   `python scripts/rag_ingest.py --bundled --force` twice. Check doc and golden counts do
   not grow on the second run. With a test key on the live relay, activate, validate,
   release and release again; check the cached licence, the agreed second-activation
   sentence (not "could not reach"), and that a failed release leaves the cache intact.
5. Record the command output, counts and paths in the private pre-v1 checklist.

### Does this change need the e2e compare?

A regression is easiest to see in the area that changed, right after the change - so ask
before the release pass, not after it. Run the trigger guide on your range:

```bash
python scripts/eval/e2e_trigger.py                      # origin/main..HEAD
python scripts/eval/e2e_trigger.py main feature-branch  # or two refs
```

It lists every changed file as **E2E** (run the full 9-story e2e compare), **E2E-PACK**
(the pre-release rerun pack above is enough) or **NONE**, each with its reason, and always
exits 0. When any file is E2E, run the full e2e compare and record its result in the
e2e baseline table (`fixtures/heldout_runs/RUNS.md`) before asking the owner for a
release pass. The trigger list lives in `scripts/eval/e2e_trigger.py` as one commented
table; extend it there when a change proves it can shift e2e behaviour. This adds no
per-PR CI model step - the full e2e compare stays manual; the weekly/trigger staging
UAT leg is separate and bounded as described above.

## Known current failures it surfaces

- t-2077 (eval-002 product path): 6 tests generated, 6 executed, 0 passed / 6 failed due
  to a redundant home-link click after navigation (q-0547); the older eval reported
  4 passed / 1 failed / 1 skipped on the same story.
- t-2078 (eval-005 fresh generation): 9/25 golden placeholders resolved (36.0%), 10
  tests generated, all 10 skipped/unverified; DOB resolves to #dob correctly, other
  fields/buttons still miss.

## Developer details

`scripts/eval/README.md` remains the command/reference guide for static, resolver and
full modes and the database/evidence details. The e2e driver is in
`scripts/eval/eval_e2e.py`; unit tests inject fake product/execution callables and never
call a real model.
