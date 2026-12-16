# Parity: where two modes, five reports and three surfaces must agree

Owner's words, 2026-10-29: "we might need a pre launch item to check that we are getting the same
output in pom and non pom. same for our evidence reports... and also of 3 input methods, cli,
streamlit and ci. we should check we have parity in situations where its expected."

This document says where parity IS expected, where it is NOT, and how it is measured. Without that
split the check is a swamp: every difference looks like a bug, and the real ones hide.

**Parity is parity of the product output, not of the interface.** Two runs agree when they produce
the same package, the same verdicts and the same report contents. Progress text, prompts, default
workspace paths and anything a person clicks are outside this gate by design.

## The fixed-input rule

With a live model every run differs, so parity is never measured on a fresh generation. One of:

- **one story, one skeleton, both modes** - the method of the archived comparator
  (`scripts/archive/debug_scripts/compare_pom_vs_standard.py`): parse the story once, generate ONE
  skeleton, hand that exact skeleton to both modes. Promoted here rather than re-invented.
- **a recorded set** - a package and an evidence set checked in under `fixtures/`, which is what
  `scripts/parity_check.py` uses today: `fixtures/golden_package/` and `fixtures/parity/sidecars/`.
  The sidecars deliberately do NOT sit in a directory named `evidence/` - that name is gitignored
  everywhere in this repo because it is the runtime output path, and a tracked fixture under it
  would need a negation exception that silently rots. A neutral name needs no exception.

Anything compared across two live model calls is noise, not parity.

## Axis 1 - POM vs flat, one fixed input

MUST agree:

- the set of tests produced (names and order) and the per-criterion verdict: resolved, skipped,
  unverified;
- the logical step sequence per test: action, target (selector or URL), and order;
- per-test pass/fail;
- evidence step count and per-step status;
- gate 1 and gate 2 numbers;
- bundle shape: the files a shopper of the export gets, minus the layout difference below.

Gate 1 and gate 2 are properties of a RUN, not of emitted source, so the offline check can only
compare them when a pair has been recorded. Until step 1b records `fixtures/parity/gates/pom.json`
and `flat.json` (each `{"gate1": ..., "gate2": ...}`), the row is printed as **pending** - not
skipped silently, and not guessed, because a guessed number would pass and prove nothing.

MAY differ (documented, checked as such, never failed):

- file layout: `pages/` plus test files (POM) vs one test file (flat);
- selectors inline (flat) vs carried by page-object methods (POM);
- step labels: the page-object call carries its label, the flat export drops it;
- export structure and the blank lines the flat strip leaves behind.

## Axis 2 - one package, five report formats

From ONE evidence set, these must state the same facts:

| format | file | must agree on |
|---|---|---|
| HTML | `report.html` | test count, passed/failed, each test's status |
| JSON | report dicts / package JSON | test count, passed/failed, per-test status |
| NDJSON | `.ndjson` | full sidecar: step order, per-step status, `page_mismatch`, `navigation` |
| JUnit | `.xml` | testcases, failures; one `<failure>` per failed test |
| CSV | `.csv` | one row per test: status, step count, step types |

Covered today by `scripts/parity_check.py`: counts and statuses in all five, the step total in CSV,
the failures in JUnit, and that NDJSON keeps `page_mismatch` and `navigation.redirected` - the two
fields a redirect or a page divergence lives in.

Not compared: HTML markup, wording, and the per-step overlay inside the HTML. The overlay has its
own tests (`tests/test_evidence_overlay_*`), and markup is presentation.

## Axis 3 - CLI, Streamlit, CI

MUST agree:

- the package produced (same files, same tests, same order);
- the verdicts (per-criterion and per-test);
- the report contents;
- the exit status: pass is 0, a failed gate is non-zero, in all three.

MUST NOT be compared:

- progress text, prompts, spinner wording;
- default workspace and output paths (each surface owns its defaults);
- anything rendered in the UI as presentation;
- timing.

**Status: the shared gate is step 2; the CI surface facts are implemented (j-0452).** The gate
still drives CLI through `cli/main.py`, the Streamlit path through its service layer
(`src/pipeline_run_service.py`, not a browser), and CI through `action.yml` plus the workflow on
one recorded input. It stays scoped to the package and the verdicts, never to the text.

### CI surface - facts and deliberate differences (j-0452)

The CI action's run now goes through `PipelineRunService` (`action/run_package.py`, called by
`action/entrypoint.sh`), the same one gate/command/recorder the CLI, menu and Streamlit use. A CI
run therefore writes the same pytest command, the same run row into the workspace
`evidence/run_results.sqlite`, the same run counter/free-tier check, the same conftest-refreshed
package reports, and - for a run-layout package - `report/junit.xml` and `logs/run.log`.

`$RESULT_DIR/report.json`, `report.md` and `report.html` carry the same fact set S as the product:
`schema_version`, `run_id`, totals (total/passed/failed/errors/skipped and duration), and one
`results` row per executed test with test name, condition_ref, criterion, story_ref, status,
duration, failure/skip reason, run-level verdict and page URL. When the package has the product's
refreshed `report.html`, CI emits that same file as `$RESULT_DIR/report.html`; otherwise it
renders from the same rows with the product's HTML writer. `failed_tests`, `repair_candidates` and
`skipped_tests` are derived from those rows.

One duration convention: when the package's refreshed product report is present,
CI uses its pytest wall-clock total (`summary.duration_s`, the same number as
`report_local.md`) for the CI report's `tests.duration_s` / `summary.duration_s`.
If there is no product package (JUnit only), the JUnit suite time is the only
available source and is used as the fallback.

Deliberate CI differences, recorded rather than gaps:

- **CI never auto-fixes by default.** `adapt` defaults to false; verified adaptation runs only on
  the opt-in `adapt: true` or a PR `/adapt` comment. Local surfaces may repair interactively.
- **CI wrapper files and comment/issue surface.** `$RESULT_DIR` holds `generate.json`,
  `summary.json`, `report.*`, `junit.xml`, `junit-evidence.xml` and the action-state file. The PR
  comment (`report.md` header + repair-candidate / `/adapt` text) and nightly issue body
  (`action/issue_body.py`, read from `report.json`) exist only in CI; no local tracker is called.
- **No Jira format in the declared CI set.** `SURFACE_FORMATS["ci_action"]` is markdown/json/html;
  nothing in CI consumes Jira and CI files an issue instead.
- **Cache copies keep the CI shape.** A generate-and-run cache hit runs the cached package copy
  (`<workspace>/cache/packages/<key>`, no `run.json`), so its evidence stays beside the package
  rather than in a run folder - the documented CI cache mechanism, not a workspace run layout.
- **No interactive plan review.** Headless and CI generate from criteria without the UI/menu
  Living Test Plan sign-off; the package differs by the absence of the review record.

### G4 - the issue (Jira) export (t-1970)

Same run, same issue export, whichever surface produced it. Facts that MUST agree:

- **Project key.** One rule everywhere: an explicit key (headless `--jira-project-key`), then the
  saved setting `jira_project_key` (what the menu field and the Streamlit field edit), then
  `TEST`. The key is trimmed, upper-cased and capped at 10 characters before it reaches
  `report_jira.md`; the `Project: KEY` header in that file is the same on the menu, the UI and
  `tancat run` for the same inputs. `PipelineReportService.build_reports` applies the rule, so a
  caller that passes no key (the UI) cannot drift to a blank header.
- **Refusal is a sentence.** On the free tier the Jira export is refused (Pro-only). The service
  returns the refusal in `PipelineReportBundle.jira_blocked`. The menu prints
  `Jira report:   not produced - <sentence>`, headless prints the same sentence and puts it in the
  JSON payload as `reports_blocked.jira`, and the UI stores `pipeline_jira_blocked` and shows it
  as a warning above the download buttons. No surface only drops the download silently.
- **CI writes no Jira report.** `action/entrypoint.sh` exports `AITEST_JIRA_EXPORT=0`. That makes
  the report service skip the gate, the generation and the file: the inner `tancat run` drops no
  incidental `report_jira.md` into the package. This matches `SURFACE_FORMATS["ci_action"] =
  ("markdown", "json", "html")` - CI's issue body and PR/MR comment are the artefacts, and a
  Jira markdown is not declared because nothing consumes it and CI never charged for it (A8/A16).
  `docs/ci.md` says the same.
- **Metering.** A Jira report that is actually written is recorded as one export in the ledger
  (`UsageMeter.record_export("jira", path)`), like CSV, NDJSON and JUnit. A refusal is recorded as
  nothing. Only a tier that grants `jira_export` passes the gate (Pro has no export cap), so
  recording changes no refusal; it keeps the ledger's export count truthful and makes the
  "exports used" figure the same story as the other metered exports.

Deliberate differences that stay: CI writes no Jira markdown (above); the local surfaces do not
write the CI issue body or the PR/MR comment (those belong to the action).

## What exists, and what this adds

| script | covers | gap this check fills |
|---|---|---|
| `scripts/export_gate.py` | both modes, artifact validity, suites run | does not compare the two modes' verdicts |
| `scripts/uat.py --flat` | two-mode plumbing over two mock sites | does not compare them to each other |
| `scripts/ci_action_selftest.py` | the CI action's own behaviour | does not compare CI to CLI or UI |
| `scripts/verify_production.py` | the product works end to end | not a cross-mode or cross-surface comparison |

## What step 1 measures, exactly

Axis 1 is measured on the **export boundary**: one recorded package is exported in both modes and
the two exports are compared. That catches the class that actually bit us - the flat strip eating a
step, a page object losing its tracker call, a bundle missing the run-history DB - because the flat
export is exactly what the product ships to a flat user.

It does **not** compare two live generations. That leg needs the shared-skeleton method above and
is step 1b, not this job; the reason is stated so nobody reads a green table as more than it is.

Axis 2 is measured on one recorded evidence set, so all five formats read the same source facts.

**What this gate does NOT do.** The fixture is the truth both sides are compared against. Flip a
value inside it - a status, a step, a count - and the gate still passes, because both sides moved
with it. This gate catches the two sides **drifting apart**, not a wrong input: whether a recorded
run is *right* is the eval gate's job (resolution accuracy, false positives, the held-out set), and
this one never re-measures it.

## Running the check

```bash
python scripts/parity_check.py              # both axes, fixed fixture, offline
python scripts/parity_check.py --json        # machine-readable rows
python scripts/parity_check.py --keep        # keep the temporary export dirs
```

It prints a table of `axis / artefact / expected / actual / verdict`, exits 1 on any unexpected
difference, and its last line carries the counts (total, per axis, differences, allowed, pending).
Quote that line rather than a number copied into prose. It lists the documented allowed differences
separately so a reviewer can see that the
difference was considered, not missed. CI runs it as the `parity-check` job beside `verify-baseline`.

No model, no browser, no network: both axes read a fixed package and a fixed evidence set.

## Adding a comparison

1. Decide the axis and say whether the artefact MUST agree or MAY differ - add it to this file
   first, with the reason.
2. Add it to `check_mode` or `check_reports` in `scripts/parity_check.py`: `report.add(...)` for a
   must, `report.allowed(...)` for a may.
3. Make it fail on difference. A check that cannot fail is not a check.
