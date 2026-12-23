"""Unit tests for report generation utilities."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from src.coverage_utils import RequirementCoverage
from src.pytest_output_parser import RunResult, TestResult
from src.report_utils import (
    build_report_dicts,
    generate_annotated_journey,
    generate_html_report,
    generate_jira_report,
    generate_local_report,
    generate_suite_heatmap,
)


@pytest.fixture
def sample_coverage() -> list[dict[str, Any]]:
    """Sample test coverage data for testing."""
    return [
        {
            "test_name": "test_login_success",
            "status": "passed",
            "duration": 2.5,
            "screenshots": [{"path": "screenshots/screenshot1.png", "description": "Login page"}],
            "error_message": "",
        },
        {
            "test_name": "test_login_failure",
            "status": "failed",
            "duration": 1.3,
            "screenshots": [{"path": "screenshots/screenshot2.png", "description": "Error state"}],
            "error_message": "AssertionError: Expected failure message",
        },
    ]


@pytest.fixture
def coverage_with_empty_screenshots_dir() -> list[dict[str, Any]]:
    """Coverage data for testing with empty screenshot directory."""
    return [
        {
            "test_name": "test_example",
            "status": "passed",
            "duration": 1.0,
            "screenshots": [],
            "error_message": "",
        }
    ]


def test_generate_local_report_empty_coverage() -> None:
    """Empty coverage list returns valid markdown."""
    result = generate_local_report([])

    assert "# Test Coverage Report" in result
    assert "## Summary" in result
    assert "**Total Tests:** 0" in result
    assert "Generated:" in result


def test_generate_jira_report_format() -> None:
    """Output contains Jira thumbnail syntax."""
    sample_data = [
        {
            "test_name": "test_example",
            "status": "passed",
            "duration": 1.0,
            "screenshots": [{"path": "screenshot.png", "description": "Test screenshot"}],
            "error_message": "",
        }
    ]

    result = generate_jira_report(sample_data)

    assert "!screenshot.png|thumbnail!" in result
    assert "test_example" in result
    # Status can be 'passed' (lowercase) - case insensitive check
    assert any(status in result.lower() for status in ["passed", "✅"])


def test_generate_html_report_no_screenshots() -> None:
    """Returns valid HTML without crashing."""
    result = generate_html_report([])

    assert "<!DOCTYPE html>" in result
    assert "<html lang='en'>" in result
    assert "</html>" in result
    assert "Test Coverage Report" in result
    # Check for stat-value and stat-label pattern with single quotes
    assert "class='stat-value'>0</div><div class='stat-label'>Total Tests</div>" in result


def test_generate_local_report_with_coverage(sample_coverage: list[dict[str, Any]]) -> None:
    """Local report includes all test details."""
    result = generate_local_report(sample_coverage)

    assert "test_login_success" in result
    assert "test_login_failure" in result
    assert "Passed:** 1" in result
    assert "**Failed:** 1" in result
    # Duration format is X.XXs (two decimal places)
    assert "**Duration:** 2.50s" in result
    assert "AssertionError" in result


def test_generate_jira_report_with_coverage(sample_coverage: list[dict[str, Any]]) -> None:
    """Jira report format is correct."""
    result = generate_jira_report(sample_coverage)

    assert "# Test Coverage Report" in result
    assert "test_login_success ✅" in result
    assert "test_login_failure ❌" in result
    assert "Total Tests: 2 | Passed: 1 | Failed: 1 | Skipped: 0 | Pending: 0 | Unknown: 0" in result


def test_generate_jira_report_with_project_key() -> None:
    """B-036 Phase 4: project key appears in the Jira report header."""
    sample_data = [
        {
            "test_name": "test_one",
            "status": "passed",
            "duration": 1.0,
            "screenshots": [],
            "error_message": "",
        }
    ]

    result = generate_jira_report(sample_data, project_key="payments")
    assert "Project: PAYMENTS" in result
    assert result.index("Project: PAYMENTS") < result.index("## Summary")


def test_generate_jira_report_omits_project_line_when_empty() -> None:
    """No project line when the key is empty (default behaviour unchanged)."""
    result = generate_jira_report([], project_key="")
    assert "Project:" not in result
    assert "## Summary" in result


def test_generate_html_report_with_coverage(sample_coverage: list[dict[str, Any]]) -> None:
    """HTML report renders properly."""
    result = generate_html_report(sample_coverage)

    assert "<div class='test-item' id='test-1'>" in result
    assert "test_login_success ✅" in result
    # HTML uses single quotes for class attributes
    assert "class='status-badge status-passed'" in result or 'class="status-badge status-passed"' in result
    # Duration format is X.XXs (two decimal places)
    assert "2.50s</span></div>" in result


def test_generate_html_report_missing_screenshot_dir() -> None:
    """HTML report handles missing screenshot directory gracefully."""
    sample_data = [
        {
            "test_name": "test_no_images",
            "status": "passed",
            "duration": 0.5,
            "screenshots": [{"path": "nonexistent.png", "description": "Missing"}],
            "error_message": "",
        }
    ]

    # Pass None explicitly
    result = generate_html_report(sample_data, screenshots_dir=None)
    assert "Test Coverage Report" in result

    # Pass non-existent directory
    with TemporaryDirectory() as tmpdir:
        fake_dir = Path(tmpdir) / "nonexistent"
        result = generate_html_report(sample_data, screenshots_dir=fake_dir)
        assert "Test Coverage Report" in result
        assert "File not found" in result or "Screenshot unavailable" in result


def test_generate_html_report_with_screenshots_in_dir() -> None:
    """HTML report embeds actual screenshots when directory provided."""
    sample_data = [
        {
            "test_name": "test_with_image",
            "status": "passed",
            "duration": 1.0,
            "screenshots": [{"path": "test_img.png", "description": "Test"}],
            "error_message": "",
        }
    ]

    with TemporaryDirectory() as tmpdir:
        screenshot_dir = Path(tmpdir) / "screenshots"
        screenshot_dir.mkdir()

        # Create a minimal PNG (1x1 pixel)
        test_img = screenshot_dir / "test_img.png"
        test_img.write_bytes(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
            b"\x00\x00\x00\x0cIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x1dIEND\xaeB`\x82"
        )

        result = generate_html_report(sample_data, screenshots_dir=screenshot_dir)

        assert "Test Coverage Report" in result
        # Should have embedded image with base64 data URI. The embed is a
        # downscaled preview (the embed-size policy), so it is a WebP.
        assert "data:image/webp;base64" in result


def test_coverage_with_unknown_status() -> None:
    """Handles unknown status correctly."""
    sample_data = [
        {
            "test_name": "test_peeky",
            "status": "unknown",
            "duration": 0.1,
            "screenshots": [],
            "error_message": "",
        }
    ]

    local_result = generate_local_report(sample_data)
    assert "unknown" in local_result.lower()

    jira_result = generate_jira_report(sample_data)
    assert "test_peeky" in jira_result


def test_build_report_dicts_uses_pending_before_run() -> None:
    """Requirements with generated tests should be pending before pytest run."""
    coverage = {
        "requirements": [
            RequirementCoverage(
                id="TC-001",
                description="Login works",
                status="covered",
                linked_tests=["test_01_login"],
            )
        ]
    }
    rows = build_report_dicts(coverage_analysis=coverage, run_result=None)
    assert rows[0]["status"] == "pending"


def test_build_report_dicts_uses_unknown_for_uncovered_without_run() -> None:
    """Uncovered requirements should remain unknown, not failed, pre-run."""
    coverage = {
        "requirements": [
            RequirementCoverage(
                id="TC-001",
                description="Login works",
                status="not_covered",
                linked_tests=[],
            )
        ]
    }
    rows = build_report_dicts(coverage_analysis=coverage, run_result=None)
    assert rows[0]["status"] == "unknown"


def test_reports_do_not_count_pending_as_failed() -> None:
    """Summary should only count true failed items in failed total."""
    coverage_rows = [
        {"test_name": "TC-001", "status": "passed", "duration": 1.0, "screenshots": [], "error_message": ""},
        {"test_name": "TC-002", "status": "pending", "duration": 0.0, "screenshots": [], "error_message": ""},
    ]
    local_report = generate_local_report(coverage_rows)
    assert "**Failed:** 0" in local_report
    assert "**Pending:** 1" in local_report


def test_build_report_dicts_maps_run_statuses() -> None:
    """Linked tests should inherit status from run results when available."""
    coverage = {
        "requirements": [
            RequirementCoverage(
                id="TC-001",
                description="Login works",
                status="covered",
                linked_tests=["test_01_login"],
            )
        ]
    }
    run_result = RunResult(
        results=[
            TestResult(
                name="test_01_login",
                status="failed",
                duration=1.2,
                error_message="assert false",
                file_path="generated_tests/test_demo.py",
            )
        ],
        total=1,
        passed=0,
        failed=1,
        errors=0,
        duration=1.2,
        raw_output="",
    )
    rows = build_report_dicts(coverage_analysis=coverage, run_result=run_result)
    assert rows[0]["status"] == "failed"


def test_build_report_dicts_maps_parameterized_run_statuses() -> None:
    """Linked tests should match run names with pytest parameter suffixes."""
    coverage = {
        "requirements": [
            RequirementCoverage(
                id="TC-001",
                description="Login works",
                status="covered",
                linked_tests=["test_01_login"],
            )
        ]
    }
    run_result = RunResult(
        results=[
            TestResult(
                name="test_01_login[chromium]",
                status="passed",
                duration=5.4,
                error_message="",
                file_path="generated_tests/test_demo.py",
            )
        ],
        total=1,
        passed=1,
        failed=0,
        errors=0,
        duration=5.4,
        raw_output="",
    )
    rows = build_report_dicts(coverage_analysis=coverage, run_result=run_result)
    assert rows[0]["status"] == "passed"
    assert rows[0]["duration"] == 5.4


def test_generate_annotated_journey_cleans_placeholder_labels(tmp_path: Path) -> None:
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    screenshot = evidence_dir / "shot.png"
    screenshot.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x1dIEND\xaeB`\x82"
    )
    sidecar = evidence_dir / "test.evidence.json"
    sidecar.write_text(
        """{
  "schema_version": "1.0",
  "test": {"name": "test_example", "condition_ref": "TC01.01", "story_ref": "S1", "status": "passed", "duration_s": 1.0},
  "page": {"url": "https://example.com/"},
  "run_history": {"total_runs": 1, "passed_runs": 1, "failed_runs": 0},
  "steps": [
    {"step": 1, "type": "navigate", "label": "Navigate to https://example.com/", "value": "https://example.com/", "screenshot": "evidence/shot.png", "element": {}, "result": {"status": "passed", "run_count": 1}},
    {"step": 2, "type": "click", "label": "{{CLICK:view cart link}}", "locator": "#cart", "screenshot": null, "element": {"viewport_pct": {"x": 40, "y": 20}}, "result": {"status": "passed", "run_count": 1}}
  ]
}""",
        encoding="utf-8",
    )

    html = generate_annotated_journey(sidecar_path=sidecar, view_mode="annotated", title="demo")
    # New simplified viewer: for passing tests, show success message + screenshot (no step-by-step)
    assert "All steps passed - the screenshot below is your evidence." in html
    # The placeholder labels are cleaned in bug_report_mode (text mode)
    text_report = generate_annotated_journey(sidecar_path=sidecar, view_mode="annotated", bug_report_mode=True)
    assert "Click: view cart link" in text_report
    assert "{{CLICK:view cart link}}" not in text_report


def test_generate_annotated_screenshot_escapes_step_text(tmp_path: Path) -> None:
    """Step labels and failure notes are free text (site copy, Playwright logs)
    that the viewer injects via innerHTML. They must go through the esc() guard
    — an unescaped "<" in a label broke the timeline row markup and could have
    injected HTML into the report."""
    from src.evidence_report import generate_annotated_screenshot

    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    screenshot = evidence_dir / "shot.png"
    screenshot.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x1dIEND\xaeB`\x82"
    )
    sidecar = evidence_dir / "test.evidence.json"
    sidecar.write_text(
        """{
  "schema_version": "1.0",
  "test": {"name": "test_example", "condition_ref": "TC01.01", "story_ref": "S1", "status": "failed", "duration_s": 1.0},
  "page": {"url": "https://example.com/"},
  "steps": [
    {"step": 1, "type": "assertion", "label": "Click the <select> box", "locator": ".text", "screenshot": "evidence/shot.png", "element": {}, "result": {"status": "failed", "run_count": 1, "error": null, "failure_note": "waiting for locator('.text') <hidden>"}}
  ]
}""",
        encoding="utf-8",
    )

    html = generate_annotated_screenshot(sidecar_path=sidecar, view_mode="annotated", title="demo")

    assert "function esc(v)" in html
    assert "${esc(label)}" in html
    assert "${esc(statusLabel(status))}" in html
    assert "${esc(failureNote)}" in html
    # free text reaches the script only as a unicode-escaped JSON payload, never as markup
    assert "\\u003cselect\\u003e box" in html
    assert "Click the <select> box</div>" not in html
    assert "<select> box" not in html


def test_generate_suite_heatmap_counts_navigation_arrivals_as_page_evidence(tmp_path: Path) -> None:
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    screenshot = evidence_dir / "shot.png"
    screenshot.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x1dIEND\xaeB`\x82"
    )
    sidecar = evidence_dir / "test.evidence.json"
    sidecar.write_text(
        """{
  "schema_version": "1.0",
  "test": {"name": "test_example", "condition_ref": "TC01.02", "story_ref": "S1", "status": "passed", "duration_s": 1.0},
  "page": {"url": "https://example.com/view_cart"},
  "run_history": {"total_runs": 1, "passed_runs": 1, "failed_runs": 0},
  "steps": [
    {"step": 1, "type": "navigate", "label": "Navigate to https://example.com/", "value": "https://example.com/", "screenshot": "evidence/shot.png", "element": {}, "result": {"status": "passed", "run_count": 1}},
    {"step": 2, "type": "click", "label": "Click: view cart link", "locator": "#cart", "screenshot": null, "element": {"viewport_pct": {"x": 54, "y": 5}}, "result": {"status": "passed", "run_count": 1}},
    {"step": 3, "type": "navigate", "label": "Navigate to https://example.com/view_cart", "value": "https://example.com/view_cart", "screenshot": "evidence/shot.png", "element": {}, "result": {"status": "passed", "run_count": 1}}
  ]
}""",
        encoding="utf-8",
    )

    html = generate_suite_heatmap(evidence_dir=evidence_dir, page_url="https://example.com/view_cart")
    assert "No evidence points found" not in html
    assert "Points" in html


def test_html_report_escapes_dynamic_text() -> None:
    """Page-derived text (errors, names, URLs) must be HTML-escaped.

    Playwright errors contain literal angle brackets ("Element is not an
    <input>"), so an unescaped report renders wrong or drops the diagnostic.
    """
    rows: list[dict[str, Any]] = [
        {
            "test_name": "test_<b>checkout</b>",
            "status": "failed",
            "duration": 1.0,
            "screenshots": [],
            "error_message": "Element is not an <input>, <textarea> or [contenteditable]",
            "failure_note": "saw <textarea> at <form>",
            "suggested_locators": ["#a > b"],
            "available_elements": [],
            "screenshot_paths": [],
            "page_url": "https://example.com/x?a=<b>&c=1",
            "page_title": "T <title>",
        }
    ]
    html = generate_html_report(rows)
    # The angle brackets must survive as text, not become tags.
    assert "<input>" not in html
    assert "&lt;input&gt;" in html
    assert "<textarea>" not in html
    assert "&lt;textarea&gt;" in html
    assert "&lt;title&gt;" in html
    # The raw page title must not survive as markup anywhere.
    assert "T <title>" not in html
    assert "test_&lt;b&gt;checkout&lt;/b&gt;" in html


def test_html_report_has_jump_nav_with_anchors(sample_coverage: list[dict[str, Any]]) -> None:
    """Long reports (8+ tests, tall screenshots) need a way to jump to a test."""
    result = generate_html_report(sample_coverage)

    assert "test-nav" in result
    assert "href='#test-1'" in result
    assert "href='#test-2'" in result
    assert "id='test-1'" in result
    assert "id='test-2'" in result
    # the failed row's nav link is highlighted
    assert "nav-failed" in result


def test_html_report_empty_coverage_has_no_nav() -> None:
    result = generate_html_report([])

    assert "<div class='test-nav'>" not in result


def test_html_report_caps_full_page_screenshot_height() -> None:
    """Evidence screenshots are full-page captures (~8,000-9,000 px tall).

    Inlined at full width they stretched the report page to ~17,000 px and
    made it unscannable; each image must sit in a fixed-height scroll box.
    """
    sample_data = [
        {
            "test_name": "test_with_image",
            "status": "passed",
            "duration": 1.0,
            "screenshots": [{"path": "tall.png", "description": "Full page"}],
            "error_message": "",
        }
    ]

    with TemporaryDirectory() as tmpdir:
        screenshot_dir = Path(tmpdir)
        (screenshot_dir / "tall.png").write_bytes(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
            b"\x00\x00\x00\x0cIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x1dIEND\xaeB`\x82"
        )
        result = generate_html_report(sample_data, screenshots_dir=screenshot_dir)

    assert "data:image/webp;base64" in result
    assert "max-height:640px" in result
    assert "overflow:auto" in result


def test_html_report_failed_row_frames_verification_as_intended_check() -> None:
    """On a red row, 'verified by element' reads like a pass. Frame it as the
    check the test was meant to run, so a failure cannot be skimmed as green."""
    failed_row: dict[str, Any] = {
        "test_name": "cart count updates",
        "status": "failed",
        "duration": 1.0,
        "screenshots": [],
        "error_message": "",
        "verification": {
            "status": "verified_by_element",
            "label": "verified by element",
            "checked": "'#cartModal'",
            "reason": "",
        },
    }
    passed_row = dict(failed_row, status="passed")
    html = generate_html_report([failed_row, passed_row])

    assert "Intended check:" in html
    assert html.count("Intended check:") == 1
    assert "Verification:" in html
    # The failed row must not carry the emit-time "verified" wording.
    failed_block = html.split("id='test-1'", 1)[1].split("id='test-2'", 1)[0]
    passed_block = html.split("id='test-2'", 1)[1]
    assert "verified by element" not in failed_block
    assert "was not proven" in failed_block
    assert "verified by element" in passed_block
    assert "&#x27;#cartModal&#x27;" in passed_block


def test_html_report_shows_package_title() -> None:
    """A saved report.html must say which run it belongs to."""
    rows: list[dict[str, Any]] = [
        {
            "test_name": "t",
            "status": "passed",
            "duration": 1.0,
            "screenshots": [],
            "error_message": "",
        }
    ]
    pkg = "test_20261012_190216_as_a_customer_i_want_to_browse_products_on_automa"
    html = generate_html_report(rows, title=pkg)

    assert f"Package: <code>{pkg}</code>" in html


def test_html_report_partial_pass_badge() -> None:
    rows: list[dict[str, Any]] = [
        {
            "test_name": "t",
            "status": "partial_pass",
            "duration": 1.0,
            "screenshots": [],
            "error_message": "",
        }
    ]
    html = generate_html_report(rows)

    assert "status-partial_pass" in html
    assert "PARTIAL_PASS" in html


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


# ---------------------------------------------------------------------------
# A15 (t-1804): a reported item names the generated test that produced it
# ---------------------------------------------------------------------------


def _coverage_and_run() -> tuple[dict[str, Any], RunResult]:
    """One criterion, linked to one generated test that ran."""
    coverage = {
        "requirements": [
            RequirementCoverage(
                id="TC01.01",
                description="1. the newsletter frequency note is visible",
                status="covered",
                linked_tests=["test_tc01_01_newsletter_frequency_note"],
            )
        ]
    }
    run = RunResult(
        results=[
            TestResult(
                name="test_tc01_01_newsletter_frequency_note[chromium]",
                status="passed",
                duration=1.5,
                error_message="",
                file_path="generated_tests/pkg_alpha/test_newsletter.py",
            )
        ],
        total=1,
        passed=1,
    )
    return coverage, run


def test_a_report_row_names_the_test_that_produced_it() -> None:
    """The criterion stays the headline; the generated test is the reference under it."""
    coverage, run = _coverage_and_run()

    rows = build_report_dicts(coverage, run)

    assert len(rows) == 1
    row = rows[0]
    assert row["test_name"] == "the newsletter frequency note is visible", "the criterion is the headline"
    assert row["test_id"] == "test_tc01_01_newsletter_frequency_note[chromium]"
    assert row["test_file"] == "generated_tests/pkg_alpha/test_newsletter.py"


def test_the_html_report_prints_the_test_name_and_its_file() -> None:
    coverage, run = _coverage_and_run()

    html = generate_html_report(build_report_dicts(coverage, run))

    assert "test_tc01_01_newsletter_frequency_note[chromium]" in html
    assert "generated_tests/pkg_alpha/test_newsletter.py" in html
    assert "Test:" in html


def test_a_row_without_a_run_falls_back_to_the_linked_test_name() -> None:
    coverage, _run = _coverage_and_run()

    row = build_report_dicts(coverage, None)[0]

    assert row["test_id"] == "test_tc01_01_newsletter_frequency_note"
    assert row["test_file"] == ""
