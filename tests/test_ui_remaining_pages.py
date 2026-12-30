"""j-0521: the remaining UI pages and the evidence output match the front-page standard.

Pins the remaining-page design pass and the evidence-output review:

- remaining page modules use native Material icons, not emoji, and plain-word statuses;
- a step after a failed step is marked "not counted" in the journey, bug report and overlay;
- the plain-text bug report humanizes raw tab/newline text and drops jargon and
  unrelated locator suggestions;
- the evidence page search table shows word statuses, not an unbranded emoji column;
- the suite and coverage heatmaps use plain words for their legends and statuses;
- a failure card in Run & Fix humanizes the same raw error text.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src.evidence_report import generate_annotated_journey, generate_annotated_screenshot
from src.heatmap_utils import generate_suite_heatmap, story_level_label

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "fixtures" / "evidence_visuals_fresh_run"
FIXTURE_EVIDENCE = FIXTURE / "runs" / "20261216-133759-generate" / "evidence"
PRODUCTS = "https://automationexercise.com/products"

_EMOJI_PATTERN = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\u2b00-\u2bff\u23e9-\u23fa\ufe0f]")


def test_ui_modules_ship_no_emoji_labels() -> None:
    """All UI page modules use Material icons / plain words, not emoji."""
    offenders: dict[str, list[str]] = {}
    for path in sorted((ROOT / "src" / "ui").glob("*.py")):
        found = _EMOJI_PATTERN.findall(path.read_text(encoding="utf-8"))
        if found:
            offenders[path.name] = sorted(set(found))
    assert offenders == {}, f"emoji left in UI modules: {offenders}"


def test_off_course_step_is_marked_in_journey_report_and_overlay() -> None:
    sidecar = FIXTURE_EVIDENCE / "test_tc01_04_cart_shows_blue_top[chromium].evidence.json"
    html = generate_annotated_journey(sidecar_path=sidecar, title="TC01.04")
    report = generate_annotated_journey(sidecar_path=sidecar, title="TC01.04", bug_report_mode=True)
    overlay = generate_annotated_screenshot(sidecar_path=sidecar, title="TC01.04", max_width=640)

    # Step 6 passed after step 5 failed - it must not read as clean evidence.
    assert "after step 5 failed - not counted" in html
    assert "passed (ran after step 5 failed - not counted)" in report
    assert "Ran after step 5 failed - not counted" in overlay
    assert "Step journey (6 steps)" in html
    assert "Step 1: [NAVIGATE]" in report


def test_one_step_journey_uses_singular_step_count() -> None:
    sidecar = FIXTURE_EVIDENCE / "test_tc01_02_add_blue_top_to_cart[chromium].evidence.json"
    html = generate_annotated_journey(sidecar_path=sidecar, title="TC01.02")
    assert "Step journey (1 step)" in html
    assert "Step journey (1 steps)" not in html


def test_bug_report_humanizes_errors_and_drops_jargon_and_unrelated_suggestions() -> None:
    sidecar = FIXTURE_EVIDENCE / "test_tc01_04_cart_shows_blue_top[chromium].evidence.json"
    report = generate_annotated_journey(sidecar_path=sidecar, title="TC01.04", bug_report_mode=True)
    assert "Text found in the section" in report
    assert "\\t" not in report and "\t" not in report
    assert "Sidecar:" not in report
    assert "Suggested high-confidence locators" not in report
    # The failed step appears once, not twice (error duplicated from the failure note).
    assert report.count("Section 'Blue Top' shows no price") == 1


def test_overlay_drops_debug_chrome_and_uses_plain_type_words() -> None:
    sidecar = FIXTURE_EVIDENCE / "test_tc01_04_cart_shows_blue_top[chromium].evidence.json"
    overlay = generate_annotated_screenshot(sidecar_path=sidecar, title="TC01.04", max_width=640)
    assert "Mode</strong>" not in overlay
    assert "sidecar" not in overlay.lower()
    assert "Failure Diagnosis" not in overlay
    assert "What went wrong" in overlay
    assert "Legend</strong>" in overlay
    assert ">Go to page<" in overlay
    assert ">Check<" in overlay
    assert "Partial pass" in overlay


def test_suite_heatmap_and_coverage_labels_are_plain_words() -> None:
    html = generate_suite_heatmap(evidence_dir=FIXTURE_EVIDENCE, page_url=PRODUCTS)
    assert "Partial (fallback)" not in html
    assert "Assertion" not in html
    assert "Direct page opens:" in html
    assert "Check" in html
    assert "Steps by result:" in html
    assert "Partial pass:" in html
    assert "1 circle shown" in html

    assert story_level_label("gap_open_question") == "Has Failures / Gaps"
    assert story_level_label("skipped_not_covered") == "Skipped (Not Covered)"


def _render_evidence_search(base_dir: str) -> None:  # pragma: no cover - executed by AppTest
    from pathlib import Path

    from src.ui.ui_evidence import EvidenceViewer

    EvidenceViewer(Path(base_dir)).render()


def test_evidence_search_table_shows_word_statuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.evidence_index as evidence_index_module

    workspace = tmp_path / "workspace"
    shutil.copytree(FIXTURE / "runs", workspace / "runs")
    (workspace / "generated_tests").mkdir()
    real_persistence = evidence_index_module.SQLitePersistence
    monkeypatch.setattr(
        evidence_index_module,
        "SQLitePersistence",
        lambda *a, **k: real_persistence(db_path=tmp_path / "page_index.sqlite"),
    )
    at = AppTest.from_function(
        _render_evidence_search,
        default_timeout=30,
        args=(str(workspace / "generated_tests"),),
    )
    at.run(timeout=30)
    assert not at.exception, at.exception

    search_tables = [df.value for df in at.dataframe if "Status" in df.value.columns and "Test" in df.value.columns]
    assert search_tables, [list(df.value.columns) for df in at.dataframe]
    table = search_tables[0]
    assert "" not in table.columns
    assert set(table["Status"]) <= {"Passed", "Failed", "Skipped", "Error", "Partial pass"}


def _render_failed_card() -> None:  # pragma: no cover - executed by AppTest
    from src.pytest_output_parser import RunResult, TestResult
    from src.ui.ui_run_results import RunResultsDisplay

    result = RunResult(
        results=[
            TestResult(
                name="test_price",
                status="failed",
                duration=0.2,
                error_message=(
                    "Section 'Blue Top' shows no price "
                    "(text='\\n\\t\\tItem\\n\\t\\tDescription\\n\\t\\tPrice\\n\\t\\t')"
                ),
                file_path="t.py",
            )
        ],
        total=1,
        failed=1,
    )
    RunResultsDisplay.render(result)


def test_run_results_failure_card_humanizes_raw_tabs() -> None:
    at = AppTest.from_function(_render_failed_card, default_timeout=20)
    at.session_state["pipeline_run_command"] = ""
    at.session_state["pipeline_criteria"] = ""
    at.session_state["pipeline_results"] = ""
    at.session_state["pipeline_saved_path"] = ""
    at.run(timeout=20)
    assert not at.exception, at.exception
    shown = " ".join(str(e.value) for e in at.error)
    assert "Text found in the section" in shown
    assert "Item Description Price" in shown
    assert "\\n" not in shown and "\\t" not in shown and "\t" not in shown
