"""j-0589: export location, suite heatmap truth, and story coverage clarity."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from src.artifact_validation import validate_suite_heatmap
from src.heatmap_utils import (
    CONFIDENCE_COLORS,
    StoryConfidence,
    build_confidence_heatmap,
    generate_suite_heatmap,
)
from src.report_builder import PAGE_FONT_FAMILY
from src.report_formatters import generate_html_report
from src.ui.ui_evidence import story_overview_explanation

ROOT = Path(__file__).resolve().parent.parent
APPTEST_TIMEOUT = 45
_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x1dIEND\xaeB`\x82"
)
_ORDER_URL = "http://127.0.0.1:8800/order.html"
_MENU_URL = "http://127.0.0.1:8800/menu.html"
_INDEX_URL = "http://127.0.0.1:8800/index.html"


# ---------------------------------------------------------------------------
# 1. Export Clean Package says where the package went and stays visible
# ---------------------------------------------------------------------------

_TEST_CODE = """\
from playwright.sync_api import Page, expect


def test_tc01_01_home(page: Page) -> None:
    page.goto("http://example.test/")
    expect(page).to_have_title("Home")
"""


def _make_generated_package(tmp_path: Path) -> tuple[Path, Path]:
    package = tmp_path / "runs" / "run-1" / "package"
    package.mkdir(parents=True)
    (package.parent / "run.json").write_text(
        json.dumps({"run_id": "run-1", "kind": "generate", "workspace": "default"}), encoding="utf-8"
    )
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": "package",
                "run_id": "run-1",
                "created_at": "2026-12-28T10:00:00",
                "source_story": "As a customer I want to order a loaf.",
                "starting_url": "http://example.test/",
                "additional_urls": [],
                "provider": "openai-local",
                "model": "llama",
                "generated_test_files": ["test_flow.py"],
                "page_object_files": [],
                "scrape_manifest_path": "",
                "reports": [],
                "evidence_paths": [],
                "run_results_count": 0,
                "last_run_at": "",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    test_file = package / "test_flow.py"
    test_file.write_text(_TEST_CODE, encoding="utf-8")
    return package, test_file


def _render_run_fix(saved_path: str) -> None:  # pragma: no cover - executed by AppTest
    import streamlit as st

    from src.storage import reset_storage
    from src.ui.streamlit_app import _init_session_state, run_fix_page

    reset_storage()
    _init_session_state()
    st.session_state["pipeline_saved_path"] = saved_path
    st.session_state["pipeline_results"] = "def test_demo(page):\n    pass\n"
    st.session_state["pipeline_criteria"] = "1. Order a loaf"
    run_fix_page()


def test_export_success_states_absolute_folder_and_stays_visible(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "1")
    for _name in (
        "TANCAT_STORAGE_ROOT",
        "AITEST_STORAGE_ROOT",
        "TANCAT_DEV_STORAGE",
        "TANCAT_WORKSPACE",
        "WORKSPACE",
    ):
        monkeypatch.delenv(_name, raising=False)
    monkeypatch.setenv("TANCAT_ARTEFACTS_ROOT", str(tmp_path / "artefacts"))
    _package, test_file = _make_generated_package(tmp_path)
    monkeypatch.setattr("src.pipeline_artifact_manager.find_existing_packages", lambda *a, **k: [])
    monkeypatch.setattr("src.pipeline_artifact_manager.find_existing_run_packages", lambda *a, **k: [])
    monkeypatch.setattr("src.ui.streamlit_app.load_setting", lambda key, default=None: default)
    monkeypatch.setattr("src.ui.streamlit_app.save_setting", lambda key, value: None)

    at = AppTest.from_function(_render_run_fix, args=(str(test_file),), default_timeout=APPTEST_TIMEOUT)
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception

    next(button for button in at.button if button.label == "Export Clean Package").click()
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    assert not at.error, [error.value for error in at.error]

    exported = list((tmp_path / "artefacts" / "exported_tests").glob("*/test_flow.py"))
    assert len(exported) == 1, list((tmp_path / "artefacts").rglob("*"))
    export_dir = exported[0].parent.resolve()

    def _success_text() -> str:
        return " ".join(str(message.value) for message in at.success)

    first = _success_text()
    assert "Test package exported to:" in first
    assert str(export_dir) in first
    assert Path(export_dir).is_absolute()
    assert "Last export:" not in " ".join(str(item.value) for item in at.info)

    # A later rerun keeps the path visible without clicking Export again.
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    assert str(export_dir) in _success_text()


# ---------------------------------------------------------------------------
# 2. Suite heatmap: truthful labels, action column, marker on the text
# ---------------------------------------------------------------------------


def _write_order_evidence(tmp_path: Path, *, test_name: str, text_pct: dict[str, float] | None = None) -> Path:
    evidence = tmp_path / "package" / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "shot.png").write_bytes(_PNG)
    element: dict[str, Any] = {
        "tag": "h1",
        "viewport_pct": {"x": 50.0, "y": 5.546875},
        "bbox": {"x": 8.0, "y": 21.4375, "width": 1264.0, "height": 37.0, "center_x": 640.0, "center_y": 39.9375},
        "doc_width": 1280,
        "doc_height": 720,
        "measured_url": _ORDER_URL,
    }
    if text_pct is not None:
        element["text_pct"] = text_pct
    sidecar = {
        "schema_version": "1.0",
        "test": {
            "name": test_name,
            "condition_ref": "T02",
            "story_ref": "S01",
            "status": "passed",
            "duration_s": 1.0,
        },
        "page": {"url": _ORDER_URL},
        "steps": [
            {
                "step": 1,
                "type": "navigate",
                "label": f"Navigate to {_INDEX_URL}",
                "value": _INDEX_URL,
                "url": _INDEX_URL,
                "frame_url": _INDEX_URL,
                "frame_doc_width": 1280,
                "frame_doc_height": 720,
                "element": {},
                "result": {"status": "passed", "run_count": 1},
            },
            {
                "step": 2,
                "type": "click",
                "label": "Order a loaf",
                "locator": 'a[href="/order.html"]',
                "url": _ORDER_URL,
                "frame_url": _ORDER_URL,
                "frame_doc_width": 1280,
                "frame_doc_height": 720,
                "screenshot": "shot.png",
                "element": {
                    "tag": "a",
                    "viewport_pct": {"x": 4.0, "y": 24.3},
                    "bbox": {"x": 8.0, "y": 166.9, "width": 86.4, "height": 17.0},
                    "doc_width": 1280,
                    "doc_height": 720,
                    "measured_url": _MENU_URL,
                },
                "result": {"status": "passed", "run_count": 1},
            },
            {
                "step": 3,
                "type": "assertion",
                "label": "order confirmation message",
                "locator": 'h1:has-text("Order Confirmation")',
                "url": _ORDER_URL,
                "frame_url": _ORDER_URL,
                "frame_doc_width": 1280,
                "frame_doc_height": 720,
                "screenshot": "shot.png",
                "element": element,
                "result": {
                    "status": "passed",
                    "run_count": 1,
                    "matched_text": "Order Confirmation",
                },
            },
        ],
    }
    path = evidence / f"{test_name}.evidence.json"
    path.write_text(json.dumps(sidecar), encoding="utf-8")
    return evidence


def _payload(html: str, name: str) -> Any:
    match = re.search(rf"const {name} = (.*?);\n", html, re.DOTALL)
    assert match is not None, f"missing {name} payload"
    return json.loads(match.group(1))


def test_order_confirmation_check_marker_sits_on_the_message_text(tmp_path: Path) -> None:
    evidence = _write_order_evidence(tmp_path, test_name="test_order_a")
    _write_order_evidence(tmp_path, test_name="test_order_b")
    html = generate_suite_heatmap(evidence_dir=evidence, page_url=_ORDER_URL, max_width=640)

    assert "Suite Heatmap - Steps on This Page" in html
    assert "Per-URL Element Coverage" not in html
    assert "<strong>Click, fill and check steps:</strong> 2 (2 shown as circles, 0 with no circle)" in html
    assert "<strong>Tests that reached this page:</strong> 2 (passed 2, failed 0, skipped 0)" in html
    assert "<strong>Direct page opens:</strong> 0" in html
    assert "Opened this page" not in html
    # The legend must not advertise step-type dot colours the circles never use.
    assert "Go to page" not in html
    assert "Action" in html and '"Check"' in html
    assert "Step label" in html and "Steps" in html

    points = _payload(html, "allPoints")
    assertion = next(p for p in points if p["type"] == "assertion" and not p.get("arrival"))
    # The h1 box spans the page; the old box centre put the circle at x=50% in
    # blank space. The marker now sits over the words "Order Confirmation".
    assert 5.0 < assertion["x"] < 20.0, assertion
    assert abs(assertion["y"] - 5.546875) < 0.01
    aggregated = _payload(html, "aggregated")
    assert len(aggregated) == 1
    assert aggregated[0]["types"] == ["assertion"]
    assert aggregated[0]["test_count"] == 2
    assert aggregated[0]["total"] == 2
    assert 5.0 < aggregated[0]["x"] < 20.0
    assert validate_suite_heatmap(evidence, _ORDER_URL) == []

    report_html = generate_html_report([], evidence_dir=evidence)
    assert "Suite Heatmap - Steps on Each Page" in report_html
    assert "It is not a page coverage map." in report_html
    assert "A page can be reached without a circle." in report_html
    assert "Per-URL Element Coverage" not in report_html


def test_order_marker_prefers_recorded_text_rectangle(tmp_path: Path) -> None:
    evidence = _write_order_evidence(
        tmp_path,
        test_name="test_order_text_pct",
        text_pct={"x": 14.25, "y": 6.5},
    )
    html = generate_suite_heatmap(evidence_dir=evidence, page_url=_ORDER_URL, max_width=640)
    points = _payload(html, "allPoints")
    assertion = next(p for p in points if p["type"] == "assertion" and not p.get("arrival"))
    assert assertion["x"] == 14.25
    assert assertion["y"] == 6.5


def test_tracker_records_text_rectangle_for_wide_text_element(tmp_path: Path) -> None:
    from unittest.mock import MagicMock

    from src.evidence_tracker import EvidenceTracker

    page_mock = MagicMock()
    page_mock.url = _ORDER_URL
    locator_mock = MagicMock()
    page_mock.locator.return_value = locator_mock
    locator_mock.first = locator_mock
    locator_mock.get_attribute.side_effect = [None, None, None]

    def _locator_evaluate(expr: str, **kwargs: Any) -> Any:
        if "tagName" in expr:
            return "h1"
        return {"x": 8.0, "y": 21.0, "width": 262.0, "height": 37.0}

    def _page_evaluate(expr: str, *args: Any) -> Any:
        if "scrollWidth" in expr:
            return {"width": 1280, "height": 720}
        return {"x": 0, "y": 0}

    locator_mock.evaluate.side_effect = _locator_evaluate
    locator_mock.bounding_box.return_value = {"x": 8.0, "y": 21.0, "width": 1264.0, "height": 37.0}
    page_mock.evaluate.side_effect = _page_evaluate
    tracker = EvidenceTracker(page_mock, "test_order", evidence_root=tmp_path)
    tracker.journey_hooked = True

    meta = tracker._get_element_metadata('h1:has-text("Order Confirmation")')
    assert meta["text_pct"]["x"] == pytest.approx((8.0 + 262.0 / 2) / 1280 * 100, abs=0.01)
    assert meta["text_pct"]["y"] == pytest.approx((21.0 + 37.0 / 2) / 720 * 100, abs=0.01)


# ---------------------------------------------------------------------------
# 3. Story coverage overview: readable contrast, page font, plain explanation
# ---------------------------------------------------------------------------


def _contrast_ratio(first: str, second: str) -> float:
    def _luminance(colour: str) -> float:
        digits = colour.lstrip("#")
        r, g, b = (int(digits[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

        def channel(part: float) -> float:
            return part / 12.92 if part <= 0.03928 else ((part + 0.055) / 1.055) ** 2.4

        return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)

    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_story_coverage_chart_is_one_flat_readable_block_with_page_font() -> None:
    story = StoryConfidence(
        "S01",
        "ai_covered_unreviewed",
        "#9FE1CB",
        3,
        3,
        0,
        0,
        tests=(("T01", "test_a", "passed"), ("T02", "test_b", "passed"), ("T03", "test_c", "passed")),
    )
    fig = build_confidence_heatmap([story])
    trace = fig.data[0]
    assert list(trace.labels) == ["S01 - Passed, not yet reviewed"]
    assert list(trace.parents) == [""]
    assert len(trace.values) == 1
    assert "3 passed, 0 failed, 0 skipped" in trace.text[0]
    assert "Passed, not yet reviewed" in trace.text[0]
    assert list(trace.textfont.color) == ["#0b1220"]
    assert _contrast_ratio("#0b1220", "#9FE1CB") >= 4.5
    assert "S01" in str(trace.customdata)
    assert fig.layout.font.family == PAGE_FONT_FAMILY
    assert fig.layout.paper_bgcolor == "#0b0f14"
    assert fig.layout.title.text is None
    annotation = " ".join(str(item.text) for item in fig.layout.annotations)
    assert "one coloured block = one user story" in annotation
    assert "Pale green = passed, not yet reviewed" in annotation
    assert "Dark green = confirmed by a tester in the test plan" in annotation


@pytest.mark.parametrize(
    ("level", "label"),
    [
        ("tester_confirmed", "Tester Confirmed"),
        ("ai_covered_unreviewed", "Passed, not yet reviewed"),
        ("partial_pending", "Partially Covered"),
        ("gap_open_question", "Has Failures / Gaps"),
        ("skipped_not_covered", "Skipped (Not Covered)"),
    ],
)
def test_every_story_block_text_has_readable_contrast(level: str, label: str) -> None:
    colour = CONFIDENCE_COLORS[level]  # type: ignore[index]
    story = StoryConfidence("S01", level, colour, 1, 1, 0, 0)  # type: ignore[arg-type]
    fig = build_confidence_heatmap([story])
    trace = fig.data[0]
    assert label in trace.labels[0]
    assert _contrast_ratio(list(trace.textfont.color)[0], list(trace.marker.colors)[0]) >= 4.5


def test_story_coverage_empty_and_zero_cases_are_honest() -> None:
    empty = build_confidence_heatmap([])
    empty_text = " ".join(str(item.text) for item in empty.layout.annotations)
    assert "No story coverage data yet." in empty_text
    assert empty.layout.font.family == PAGE_FONT_FAMILY

    zero = StoryConfidence("S01", "ai_covered_unreviewed", "#9FE1CB", 0, 0, 0, 0, tests=())
    fig = build_confidence_heatmap([zero])
    assert "0 passed, 0 failed, 0 skipped" in fig.data[0].text[0]
    assert story_overview_explanation([zero]) == "Story S01 has no recorded tests yet."
    assert story_overview_explanation([]) == ""


def test_story_overview_explanation_names_the_green_block_meaning() -> None:
    passed = StoryConfidence("S01", "ai_covered_unreviewed", "#9FE1CB", 3, 3, 0, 0, tests=(("T01", "a", "passed"),))
    sentence = story_overview_explanation([passed])
    assert "Story S01 has 3 tests: 3 passed, 0 failed, 0 skipped." in sentence
    assert "pale green" in sentence and '"Passed, not yet reviewed"' in sentence

    failed = StoryConfidence("S01", "gap_open_question", "#F09595", 1, 0, 1, 0)
    assert "pink" in story_overview_explanation([failed])
    skipped = StoryConfidence("S01", "skipped_not_covered", "#6B7280", 1, 0, 0, 1)
    assert "grey" in story_overview_explanation([skipped])
    confirmed = StoryConfidence("S01", "tester_confirmed", "#1D9E75", 1, 1, 0, 0)
    assert "dark green" in story_overview_explanation([confirmed])
    two = [passed, failed]
    assert "2 stories" in story_overview_explanation(two)


def test_coverage_heatmap_ui_shows_the_plain_explanation_for_green_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.heatmap_utils import StoryConfidence as _Story
    from src.ui import ui_evidence

    story = _Story(
        "S01",
        "ai_covered_unreviewed",
        "#9FE1CB",
        3,
        3,
        0,
        0,
        tests=(("T01", "test_one", "passed"), ("T02", "test_two", "passed"), ("T03", "test_three", "passed")),
    )
    monkeypatch.setattr(ui_evidence, "build_story_confidence", lambda *a, **k: [story])

    def _panel(path: str) -> None:  # pragma: no cover - executed by AppTest
        from pathlib import Path

        from src.ui.ui_evidence import EvidenceViewer

        EvidenceViewer(Path(path))._render_coverage_heatmap(Path(path))

    at = AppTest.from_function(_panel, args=(str(tmp_path),), default_timeout=20)
    at.run(timeout=20)
    assert not at.exception, at.exception
    text = " ".join([str(card.value) for card in at.caption] + [str(item.value) for item in at.markdown])
    assert "Each block is one story. This run has one story" in text
    assert "Story S01 has 3 tests: 3 passed, 0 failed, 0 skipped." in text
    assert "pale green" in text
    assert "Passed, not yet reviewed" in text
    assert [str(item.value) for item in at.subheader] == ["Story coverage overview"]
