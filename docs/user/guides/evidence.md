---
description: The evidence and reports a TanCat run writes - per-step records, screenshots, run history, and HTML, CSV, NDJSON, and JUnit XML exports.
---

# Evidence and reports

Every run writes evidence you can inspect. TanCat records each step, captures a
screenshot, and keeps a run history, so a passing suite is something you can
audit rather than something you take on trust.

## What is captured

For each test, a JSON **evidence file** records:

- the test name, the requirement and story it came from, status and duration;
- the page each step ran on;
- every step - type, label, locator, value, and the element it matched;
- the screenshot file for that step;
- the result of the step: passed/failed, elapsed time, run count;
- a run history (total / passed / failed) across re-runs.

A trimmed evidence file looks like this:

```json
{
  "schema_version": "1.0",
  "test": {
    "name": "test_01_login[chromium]",
    "condition_ref": "TC-01",
    "story_ref": "S01",
    "status": "passed",
    "duration_s": 5.095
  },
  "page": { "url": "https://www.saucedemo.com/inventory.html" },
  "run_history": { "total_runs": 3, "passed_runs": 3, "failed_runs": 0 },
  "steps": [
    {
      "step": 1,
      "type": "navigate",
      "label": "Navigate to https://www.saucedemo.com/",
      "locator": null,
      "value": "https://www.saucedemo.com/",
      "screenshot": "evidence/test_01_login[chromium]_0_navigate_1791366461.png",
      "url": "https://www.saucedemo.com/",
      "result": { "status": "passed", "elapsed_ms": 3355, "run_count": 3 }
    }
  ]
}
```

## Where the files land

Generated tests, run packages, evidence and reports are artefacts you can open. On Windows
they live under `Documents\TanCat\` (the Windows Documents Known Folder; `~/TanCat` on macOS
and Linux). A run package has this shape, with a named workspace adding `<workspace>\` before
`runs\`:

```
Documents\TanCat\
`-- runs\<run-id>\
    |-- package\                                # the pytest file, pages, manifests and reports
    |-- evidence\
    |   |-- test_<name>[chromium].evidence.json     # one evidence file per test
    |   `-- test_<name>[chromium]_<n>_<type>_<ts>.png  # one screenshot per step
    |-- report\junit.xml
    `-- logs\run.log
```

Older flat packages are not moved by this release: any legacy flat package already under a
`generated_tests\` folder keeps its own `generated_tests\<package>\evidence\` folder in place.
State stays in `%LOCALAPPDATA%\TanCat\` (`~/.local/share/TanCat` off
Windows); its `evidence\` folder holds the shared stores (a named workspace adds
`<workspace>\`):

| File | Holds |
|---|---|
| `run_results.sqlite` | Run history across packages. |
| `rag_store.db` | The local, site-scoped learning store (no telemetry). |
| `.usage_ledger.json` | The free-tier run/export counters. |

Set `TANCAT_ARTEFACTS_ROOT` to move generated work elsewhere; `TANCAT_STORAGE_ROOT` (or the
older `AITEST_STORAGE_ROOT`) keeps the single-root layout with all state and work under one
folder. Runs written by older releases under `%LOCALAPPDATA%\TanCat` are left untouched, not
moved.

## The Evidence & Reports screen

![The Evidence & Reports screen: tabs for per-test results and overview, suite
heatmap, coverage heatmap and test durations; Search tests with filters and
export; and the Test pack overview with total runs, average pass rate,
pass/fail counts, a health trend chart and a coverage donut.](../assets/streamlit-evidence.png)

*The Evidence & Reports screen: search, export and per-test results first, then
the test pack overview with its health trend chart and coverage donut.*

Four tabs cover the different questions:

- **Per-test results & overview** - the searchable, filterable table of every
  test result, export in several formats, and the test pack overview totals and
  charts.
- **Suite heatmap** - where the tests clicked, filled, or checked on each page.
  Each circle is one element, with its result and the number of tests that used
  it. It is not a page coverage map.
- **Coverage heatmap** - the story coverage overview: one block per story,
  showing its tests passed, failed, or were skipped.
- **Test durations** - how long each test took, and how a test journey unfolded
  over time.

## Search and export from the command line

The same evidence is available headlessly through `cli.evidence_cli`:

```bash
# Find every failed step that mentions "cart"
python -m cli.evidence_cli search --query "cart" --status failed --verbose

# Drill into result #3 from the last search
python -m cli.evidence_cli detail 3

# Export a JUnit XML file for a CI job
python -m cli.evidence_cli export --format junit -o junit.xml

# Export only failed evidence as CSV
python -m cli.evidence_cli export --format csv --status failed -o evidence.csv
```

`search` also accepts `--domain`, `--condition-prefix`, `--story-ref` and
`--step-type`. `export` accepts `--format csv|ndjson|junit` and the same filters.

## Evidence bundle

The evidence zip is raw evidence only: it contains the files in the run's `evidence/`
folder under `evidence/...`. It adds no manifest, file hashes, run or package id header,
logs or generated reports; it does not copy the workspace results database unless a
database file already sits in the evidence folder.

## Reports

The same data can be rendered as a standalone HTML report, local Markdown, or
Jira-ready Markdown to paste or attach into a Jira issue. Jira-ready Markdown
requires a Pro licence. The HTML report embeds
the screenshots and the step table, so it can be
attached to a ticket and read without the tool.

## Next

- [Licensing and tiers](../reference/licensing.md)
