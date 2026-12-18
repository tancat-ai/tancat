# Evaluation: what we measure and how to run it

There are two different evaluation questions, and they need two different tools:

1. **Did a code change regress locator extraction or matching?** - the **static** eval.
   Fast, offline, deterministic; runs on every change in pre-commit/CI. It freezes
   scraped pages and captured generated code and compares locators with golden keys.
2. **What does a buyer actually get from story to executed tests?** - the **e2e**
   eval (`eval_harness.py run --mode e2e`). It runs the real product path with a real
   local model, saves the buyer package and executes it with the product run service,
   then measures criteria coverage, fresh resolution accuracy, execution outcomes,
   false positives and time. It is manual / pre-release only; CI has no model.

The two numbers are not interchangeable. A static score says nothing about whether the
product's generated tests execute; an e2e score says nothing about a quick locator
regression.

## Modes at a glance

| Mode | Command | What it runs | Model/browser | Cadence |
|---|---|---|---|---|
| static | `run --mode static` | captured code vs golden keys | no / no | every change (CI) |
| resolver | `run --mode resolver` | resolution against frozen scraped pages | no / no | resolver/RAG changes |
| full | `run --mode full [--regenerate]` | captured code (or direct orchestrator) + pytest | optional / yes | milestones |
| e2e | `run --mode e2e` | product path: ui_pipeline -> package -> PipelineRunService -> pytest | yes / yes | manual, pre-release |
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
- verification split (golden/element, page arrival, unverified), plus explicit run-health
  statuses: `model_unavailable` (preflight model endpoint failed), `generation_error`
  (product generation failed), `package_missing` (no package directory or saved test
  path), `run_error` (executor failed or its outcome could not be read). These are
  recorded as statuses, never zero-valued results; a healthy story records `ok`.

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
  `e2e/<story>/conditions.json`, generation-time verdict snapshot and outcome JSON;
  `write_run_evidence` gives `manifest.json`/`results.json`/`emitted/`/`junit/`.
- A **valid e2e baseline** is a complete dataset leg (all dataset stories present in every
  repeat, no failed/incomplete stories), at least 3 repeats, and matching dataset key,
  model (path/build/server defaults), temperature, thinking, RAG state, pom mode and
  pytest settings. It is stored as a named `repeat_group` in `eval_runs`; `RUNS.md`
  indexes recorded legs; there is no separate e2e score file.
- Compare with:
  `eval_harness.py e2e-compare <baseline-repeat-group> <candidate-repeat-group> --db <db>`.
  It prints median/range deltas and returns 6 when not comparable, 2 when a regression is
  flagged, 0 otherwise. A missing database on a fresh storage root returns 6 with a
  NOT COMPARABLE message and is never created by the compare command. Regressions are: a criterion that passed in every baseline repeat
  failing now, a new false positive, or criteria coverage/tests generated below the
  baseline minimum. The static 90% target is not inherited.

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

Do not run e2e in CI or on every PR. It needs the real local model (~36GB VRAM for the
27B model), a browser, and live-site access; a full 9-story pass is roughly 30-60 minutes
and 3 repeats 1.5-3 hours (measured seeds: eval-002 ~3.2 min for 6 conditions; eval-005
generation ~205s). Static mode remains the per-change gate.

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
