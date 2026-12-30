"""j-0462: the Evidence page's clarity, wording and layout fixes.

One test per owner defect (d-0334 to d-0352, skipping d-0348 which is the
eval-harness job), pinned against the 16 Dec run fixture and small synthetic
sidecars where the fixture has no such data.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.evidence_report import (
    _build_overlay_model,
    generate_annotated_journey,
    generate_annotated_screenshot,
)
from src.gantt_utils import (
    build_durations_csv,
    build_gantt_chart,
    build_gantt_rows,
    build_gantt_summary_sentences,
    load_gantt_entries,
)
from src.heatmap_utils import (
    build_confidence_heatmap,
    build_story_confidence,
    generate_suite_heatmap,
)
from src.report_builder import EVIDENCE_FONT_FAMILY, PAGE_FONT_FAMILY

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_EVIDENCE = ROOT / "fixtures" / "evidence_visuals_fresh_run" / "runs" / "20261216-133759-generate" / "evidence"
PRODUCTS = "https://automationexercise.com/products"

_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x1dIEND\xaeB`\x82"
)


def _sidecar_with_suggestions(tmp_path: Path, suggestions: list[dict[str, str]]) -> Path:
    evidence = tmp_path / "package" / "evidence"
    evidence.mkdir(parents=True)
    (evidence / "shot.png").write_bytes(_PNG)
    sidecar = {
        "schema_version": "1.0",
        "test": {
            "name": "test_price[chromium]",
            "condition_ref": "TC01.04",
            "story_ref": "S04",
            "status": "failed",
            "duration_s": 1.0,
        },
        "page": {"url": "https://automationexercise.com/view_cart"},
        "steps": [
            {
                "step": 5,
                "type": "assertion",
                "label": "Blue Top price",
                "locator": ":is(h1,h2,h3,h4,h5,h6):has-text('Blue Top')",
                "screenshot": "evidence/shot.png",
                "element": {},
                "url": "https://automationexercise.com/view_cart",
                "frame_url": "https://automationexercise.com/view_cart",
                "frame_doc_width": 1280,
                "frame_doc_height": 847,
                "result": {
                    "status": "failed",
                    "run_count": 1,
                    "error": "Section 'Blue Top' shows no price (text='\\n\\t\\tItem\\n\\t\\tPrice\\n\\t\\t')",
                    "diagnosis": {"suggested_locators": suggestions},
                },
            }
        ],
    }
    path = evidence / "test_price.evidence.json"
    path.write_text(json.dumps(sidecar), encoding="utf-8")
    return path


# --- d-0334 / d-0341: no-plan coverage explanation hidden, plain when loaded ---


def test_coverage_ring_hides_unloaded_test_plan_jargon() -> None:
    from src.ui.ui_evidence import coverage_ring

    stories = build_story_confidence(FIXTURE_EVIDENCE)
    labels, values, _colors, caption = coverage_ring(stories, None)
    assert "Tester confirmed" not in labels
    assert "Has failures" in labels
    assert dict(zip(labels, values, strict=True))["Has failures"] == 1
    assert "Living Test Plan" not in caption and "No test plan" not in caption
    assert caption == ""

    labels_loaded, _values, _colors, caption_loaded = coverage_ring(stories, {"confirmed_ids": []})
    assert "Tester confirmed" in labels_loaded
    assert caption_loaded == "Tester confirmed = you signed this story off in the test plan."


# --- d-0335: ring says it counts stories, not tests ---------------------------


def test_coverage_ring_slices_are_plain_and_story_level() -> None:
    from src.ui.ui_evidence import coverage_ring

    stories = build_story_confidence(FIXTURE_EVIDENCE)
    labels, values, _colors, _caption = coverage_ring(stories, None)
    assert labels == ["Has failures", "Passed, not yet reviewed", "Skipped, not covered"]
    assert sum(values) == 1, "one story slice, not four test slices"


# --- d-0336: the raw T/N error box is readable and named ----------------------


def test_price_failure_shows_readable_section_text_not_tab_noise() -> None:
    sidecar = FIXTURE_EVIDENCE / "test_tc01_04_cart_shows_blue_top[chromium].evidence.json"
    html = generate_annotated_journey(sidecar_path=sidecar, title="TC01.04")
    assert "Text found in the section" in html
    assert "Item Description Price Quantity Total" in html
    # The old box was full of literal escaped tabs/newlines (rendered as T/N noise).
    error_match = re.search(r"<pre style='[^>]*>(.*?)</pre>", html, re.DOTALL)
    assert error_match is not None
    assert "\\t" not in error_match.group(1) and "\\n" not in error_match.group(1)


# --- d-0337: only relevant locator suggestions are shown, labelled honestly ---


def test_unrelated_suggested_locators_are_hidden_and_explained(tmp_path: Path) -> None:
    sidecar = _sidecar_with_suggestions(
        tmp_path,
        [
            {"locator": "#header", "confidence": "high"},
            {"locator": "#footer", "confidence": "high"},
        ],
    )
    html = generate_annotated_journey(sidecar_path=sidecar, title="TC01.04")
    assert "#header" not in html and "#footer" not in html
    assert "No alternative locator related to this check was found on the page." in html
    assert "Suggested locators" not in html


def test_relevant_suggestion_shows_stability_not_false_relevance(tmp_path: Path) -> None:
    sidecar = _sidecar_with_suggestions(
        tmp_path,
        [
            {"locator": "#header", "confidence": "high"},
            {"locator": "#blue-top-price", "confidence": "high"},
        ],
    )
    html = generate_annotated_journey(sidecar_path=sidecar, title="TC01.04")
    assert "#blue-top-price" in html
    assert "#header" not in html
    assert "Possible locators for this check" in html
    assert "selector stability: high" in html
    assert "copy one to fix your test" not in html


# --- d-0338 / d-0339: suite heatmap labels, layouts, table link ---------------


def test_suite_heatmap_summary_explains_checks_tests_and_screenshots() -> None:
    html = generate_suite_heatmap(evidence_dir=FIXTURE_EVIDENCE, page_url=PRODUCTS)
    assert "<strong>Click, fill and check steps:</strong> 9 (7 shown as circles, 2 with no circle)" in html
    assert "Passed: 5" in html and "Failed: 1" in html and "Skipped: 1" in html and "After failure: 2" in html
    assert "Direct page opens:</strong> 4" in html
    assert "<strong>Tests that reached this page:</strong> 4 (passed 1, failed 2, skipped 1)" in html
    assert "evidence points" not in html
    assert "Points:" not in html
    assert "Screenshot 1 of 2" in html and "Screenshot 2 of 2" in html
    assert "page height 8729 px" in html and "page height 7813 px" in html
    assert "click, fill and check steps, " in html and "circles shown" in html


def test_suite_heatmap_table_names_what_was_checked_and_links_circles() -> None:
    html = generate_suite_heatmap(evidence_dir=FIXTURE_EVIDENCE, page_url=PRODUCTS)
    assert "Elements on this screenshot" in html
    assert "click a circle to highlight its row" in html
    assert "Step label" in html
    assert "A step is one action or check in one test." in html
    assert "These steps failed or were skipped before an element could be found" in html
    assert "Steps with no position on the screenshot (2)" in html
    # clicking / hovering a circle now reaches the table row
    assert "highlightRow" in html
    assert "data-element-idx" in html


# --- d-0340: one font family across generated panels and charts --------------


def test_all_evidence_views_use_the_page_font_family() -> None:
    journey = generate_annotated_journey(
        sidecar_path=FIXTURE_EVIDENCE / "test_tc01_01_product_list_displayed[chromium].evidence.json",
        title="TC01.01",
    )
    overlay = generate_annotated_screenshot(
        sidecar_path=FIXTURE_EVIDENCE / "test_tc01_01_product_list_displayed[chromium].evidence.json",
        title="TC01.01",
    )
    heatmap = generate_suite_heatmap(evidence_dir=FIXTURE_EVIDENCE, page_url=PRODUCTS)
    for html in (journey, overlay):
        assert EVIDENCE_FONT_FAMILY in html
    assert PAGE_FONT_FAMILY in heatmap
    stories = build_story_confidence(FIXTURE_EVIDENCE)
    assert build_confidence_heatmap(stories).layout.font.family == PAGE_FONT_FAMILY
    entries = load_gantt_entries(FIXTURE_EVIDENCE)
    assert build_gantt_chart(entries).layout.font.family == EVIDENCE_FONT_FAMILY


# --- d-0342 / d-0343: coverage blocks say what they are, dark readable hover --


def test_coverage_heatmap_blocks_name_story_counts_and_status() -> None:
    stories = build_story_confidence(FIXTURE_EVIDENCE)
    assert stories[0].tests, "story confidence carries its tests"
    fig = build_confidence_heatmap(stories)
    trace = fig.data[0]
    text = " ".join(str(t) for t in trace.text)
    assert "S01" in text
    assert "1 passed" in text and "2 failed" in text and "1 skipped" in text
    assert any("one coloured block = one user story" in str(a.text) for a in fig.layout.annotations)


def test_coverage_hover_tooltip_is_dark_with_light_text_and_plain_words() -> None:
    stories = build_story_confidence(FIXTURE_EVIDENCE)
    fig = build_confidence_heatmap(stories)
    hover = fig.layout.hoverlabel
    assert str(hover.bgcolor).lower() == "#111827"
    assert str(hover.font.color).upper() == "#F9FAFB"
    trace = fig.data[0]
    template = str(trace.hovertemplate)
    assert "customdata" in template
    flat_custom = " ".join(" ".join(str(x) for x in row) for row in trace.customdata)
    assert "Story S01" in flat_custom
    assert "1 passed, 2 failed, 1 skipped" in flat_custom
    assert "Total Tests" not in template


# --- d-0344 / d-0345: durations copy in plain words, CSV export --------------


def test_durations_chart_and_summary_use_tester_words() -> None:
    entries = load_gantt_entries(FIXTURE_EVIDENCE)
    rows, title = build_gantt_rows(entries)
    assert title == "Test durations"
    assert "call time" not in title.lower() and "sidecar" not in title.lower()
    fig = build_gantt_chart(entries)
    assert "Test duration (seconds)" == fig.layout.xaxis.title.text
    assert "sidecar" not in str(fig.layout.xaxis.title.text).lower()
    fastest, slowest, coverage = build_gantt_summary_sentences(entries)
    assert "Fastest test: TC01.01" in fastest
    assert "Slowest test: TC01.03" in slowest
    assert coverage == "Tests in this run: 4."
    assert rows


def test_durations_csv_has_summary_and_every_test() -> None:
    entries = load_gantt_entries(FIXTURE_EVIDENCE)
    csv_text = build_durations_csv(entries)
    assert "Fastest test,TC01.01 (11.19s)." in csv_text
    assert "Slowest test,TC01.03 (18.43s)." in csv_text
    assert "Coverage,Tests in this run: 4." in csv_text
    assert "Condition,Test name,Status,Duration (seconds)" in csv_text
    for entry in entries:
        assert entry.condition_ref in csv_text
    data_lines = csv_text.splitlines()[6:]
    assert data_lines[0].startswith("TC01.03,")
    assert any(line.startswith("TC01.01,") for line in data_lines)


def test_durations_tab_offers_one_csv_export_button(monkeypatch: pytest.MonkeyPatch) -> None:
    from streamlit.testing.v1 import AppTest

    def _panel(evidence_dir: str) -> None:  # pragma: no cover - executed by AppTest
        from pathlib import Path

        from src.ui.ui_evidence import EvidenceViewer

        EvidenceViewer(Path(evidence_dir).parent.parent)._render_gantt_timeline(Path(evidence_dir))

    at = AppTest.from_function(_panel, default_timeout=30, args=(str(FIXTURE_EVIDENCE),))
    at.run(timeout=30)
    assert not at.exception, at.exception
    buttons = at.get("download_button")
    assert len(buttons) == 1
    assert getattr(buttons[0], "label", None) == "Export durations (CSV)"


# --- d-0346 / d-0347: one export control, outside the filters expander --------


def test_evidence_export_is_one_control_with_a_format_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    from streamlit.testing.v1 import AppTest

    import src.usage_meter as meter_module

    monkeypatch.setattr(meter_module.UsageMeter, "assert_export_allowed", lambda self, name: None)

    def _panel() -> None:  # pragma: no cover - executed by AppTest
        from unittest.mock import MagicMock as _Mock

        from src.ui.ui_evidence import render_export_downloads

        render_export_downloads(_Mock())

    at = AppTest.from_function(_panel, default_timeout=15)
    at.run(timeout=15)
    assert not at.exception
    assert len(at.get("download_button")) == 1
    assert getattr(at.get("download_button")[0], "label", None) == "Download export"
    assert len(at.selectbox) == 1 and len(at.selectbox[0].options) == 3


def test_export_is_not_inside_the_more_filters_expander() -> None:
    source = (ROOT / "src" / "ui" / "ui_evidence.py").read_text(encoding="utf-8")
    expander_pos = source.index('"More filters"')
    export_call_pos = source.index("render_export_downloads(", expander_pos)
    # render_export_downloads is dedented back to the search function level, not
    # nested inside the expander block (every line inside the block is indented
    # further than the `with st.expander` line).
    line_start = source.rfind("\n", 0, expander_pos) + 1
    line_end = source.find("\n", expander_pos)
    expander_line = source[line_start:line_end]
    expander_indent = len(expander_line) - len(expander_line.lstrip(" "))
    export_line = source[:export_call_pos].splitlines()[-1] + "render_export_downloads("
    export_indent = len(export_line) - len(export_line.lstrip(" "))
    assert export_indent == expander_indent, (export_indent, expander_indent)
    assert "More filters & export" not in source


# --- d-0349 / d-0350: overlay short line, one-time help, step-number marker ---


def test_overlay_caption_is_one_line_and_details_are_in_collapsed_help() -> None:
    sidecar = FIXTURE_EVIDENCE / "test_tc01_04_cart_shows_blue_top[chromium].evidence.json"
    html = generate_annotated_screenshot(sidecar_path=sidecar, title="TC01.04", max_width=640)
    assert "The number in each square is the step number" in html
    assert "<details" in html and "How to read this overlay" in html
    assert "<details open" not in html
    # frame labels are sequential screenshots, with the step they came from
    labels = re.findall(r"Screenshot (\d+) of (\d+) - step (\d+) \(([A-Za-z ]+)\)", html)
    assert labels, "the screenshot labels are missing"
    assert [int(n) for n, _total, _step, _type in labels] == list(range(1, len(labels) + 1))
    assert all(total == str(len(labels)) for _n, total, _step, _type in labels)
    assert "Frame 2" not in html
    # markers are squares now, distinct from the heatmap's circles
    assert "<rect x=" in html
    assert "Step 1: " not in html


def test_overlay_flags_steps_that_check_the_same_element() -> None:
    sidecar = FIXTURE_EVIDENCE / "test_tc01_01_product_list_displayed[chromium].evidence.json"
    html = generate_annotated_screenshot(sidecar_path=sidecar, title="TC01.01")
    assert "Heads up" in html
    assert "steps 2, 3, 4 all checked the same element" in html
    assert ".text-center.title" in html
    assert "One element cannot confirm separate checks." in html
    # timeline rows show what each step actually checked
    assert "checkedLocator" in html
    assert "matched_text" in html


def test_overlay_model_reports_duplicate_checked_locators() -> None:
    import src.evidence_report as report_module

    sidecar = report_module._safe_read_json(
        FIXTURE_EVIDENCE / "test_tc01_01_product_list_displayed[chromium].evidence.json"
    )
    assert sidecar is not None
    model = _build_overlay_model(sidecar["steps"])
    assert model["duplicates"] == [{"locator": ".text-center.title", "steps": [2, 3, 4]}]


# --- d-0351: run history matches parameterised test names ---------------------


def test_run_history_matches_test_name_with_or_without_parameter_suffix() -> None:
    from types import SimpleNamespace

    from src.ui.ui_evidence import _history_rows_for_test

    run = SimpleNamespace(
        run_id="20261216-133759-generate",
        results=[
            SimpleNamespace(
                name="test_tc01_01_product_list_displayed", status="passed", duration=11.194, error_message=""
            ),
            SimpleNamespace(
                name="test_tc01_02_add_blue_top_to_cart", status="skipped", duration=7.777, error_message=""
            ),
        ],
    )
    rows = _history_rows_for_test("test_tc01_01_product_list_displayed[chromium]", [run])
    assert len(rows) == 1
    assert rows[0]["Run Date"] == "2026-12-16 13:37"
    assert rows[0]["Status"] == "passed" and rows[0]["Duration (s)"] == 11.194
    assert _history_rows_for_test("test_missing[chromium]", [run]) == []


def test_run_history_keeps_an_unparseable_run_id_plain() -> None:
    from src.ui.ui_evidence import _format_run_id_date

    assert _format_run_id_date("20261216-133759-generate") == "2026-12-16 13:37"
    assert _format_run_id_date("manual-run") == "manual-run"
