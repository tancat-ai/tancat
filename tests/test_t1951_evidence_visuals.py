"""t-1951: the Evidence screen's visuals, checked against a fixture of the fresh run.

The fixture is the 2026-12-16 13:37:59-generate run shape (1 passed, 2 failed,
1 skipped, one story, a sibling run-layout evidence directory): four sidecars,
three screenshots, the real layout sizes (products 1280x8729 and 1280x7813,
cart 1280x847) and a failed assertion with no element bbox.

These tests pin the eight review points of t-1939:
0. the page finds a fresh run's evidence (the run-paths layout);
1. the suite heatmap shows the failures, draws every layout, counts tests;
2. coverage counts ONE story and does not call a skip covered;
3. the duration chart is ordered, has no invented starts or total;
4. the Health Trend reads on the dark page and uses one pass-rate definition;
5. the coverage ring says what "confirmed" means;
6. the per-test record comes before the dashboard;
7. the validators catch the old lies.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from src.artifact_validation import (
    validate_gantt_chart,
    validate_run_history_chart_theme,
    validate_story_confidence,
    validate_suite_heatmap,
)
from src.gantt_utils import (
    build_gantt_chart,
    build_gantt_rows,
    build_gantt_summary_sentences,
    load_gantt_entries,
)
from src.heatmap_utils import (
    build_confidence_heatmap,
    build_story_confidence,
    generate_suite_heatmap,
    story_level_counts,
)
from src.paths import list_run_evidence_dirs
from src.run_history_chart import build_run_history_chart, pass_rate_percent
from tests.apptest_support import APPTEST_TIMEOUT

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = REPO_ROOT / "fixtures" / "evidence_visuals_fresh_run"
RUN_ID = "20261216-133759-generate"
PRODUCTS = "https://automationexercise.com/products"
CART = "https://automationexercise.com/view_cart"


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    """A copy of the fixture as a storage workspace: runs/ present, generated_tests/ empty."""
    shutil.copytree(FIXTURE / "runs", tmp_path / "runs")
    (tmp_path / "generated_tests").mkdir()
    return tmp_path


@pytest.fixture()
def evidence_dir(workspace: Path) -> Path:
    return workspace / "runs" / RUN_ID / "evidence"


# ---------------------------------------------------------------------------
# 0. Discovery: the page finds a fresh run's evidence
# ---------------------------------------------------------------------------


class TestDiscoveryFindsTheRunLayout:
    def test_run_layout_evidence_is_found_from_the_generated_tests_dir(self, workspace: Path) -> None:
        from src.ui_pipeline import find_all_evidence_dirs, find_evidence_sidecars, find_sidecar_for_test

        base_dir = workspace / "generated_tests"
        sidecars = find_evidence_sidecars(base_dir)
        assert len(sidecars) == 4, sidecars
        assert all(p.parent == workspace / "runs" / RUN_ID / "evidence" for p in sidecars)

        dirs = find_all_evidence_dirs(base_dir)
        assert dirs == [workspace / "runs" / RUN_ID / "evidence"]
        assert list_run_evidence_dirs(workspace) == dirs
        assert find_sidecar_for_test(base_dir, "test_tc01_03_confirmation_message") is not None

    def test_the_evidence_index_indexes_the_run_layout(self, workspace: Path, tmp_path: Path) -> None:
        from src.evidence_index import EvidenceIndex
        from src.sqlite_persistence import SQLitePersistence

        index = EvidenceIndex(db=SQLitePersistence(db_path=tmp_path / "idx.sqlite"))
        indexed = index.build_or_refresh(base_dir=workspace / "generated_tests")
        assert indexed == 4
        results = index.search(limit=50)
        assert len(results) == 4
        assert all(index.get_test_package_path(r.sidecar_path).exists() for r in results)
        assert {r.test_package for r in results} == {RUN_ID}

    def test_the_evidence_page_finds_the_run_and_lists_per_test_first(
        self, workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from streamlit.testing.v1 import AppTest

        import src.evidence_index as evidence_index_module

        # The panel builds a default EvidenceIndex(); point its DB at this test's
        # own file so rows from other tests in the same worker cannot leak in.
        real_persistence = evidence_index_module.SQLitePersistence
        monkeypatch.setattr(
            evidence_index_module,
            "SQLitePersistence",
            lambda *a, **k: real_persistence(db_path=tmp_path / "page_index.sqlite"),
        )

        at = AppTest.from_function(
            _evidence_page_panel, default_timeout=APPTEST_TIMEOUT, args=(str(workspace / "generated_tests"),)
        )
        at.run(timeout=APPTEST_TIMEOUT)
        assert not at.exception, at.exception
        assert not any("No evidence sidecars found yet" in str(i.value) for i in at.info)
        assert any("4 of 4 tests indexed" in str(c.value) for c in at.caption), [c.value for c in at.caption]

        # Point 6: the per-test record comes before the dashboard overview.
        headers = [str(s.value) for s in at.subheader]
        search_idx = next(i for i, h in enumerate(headers) if "Search tests" in h)
        overview_idx = next(i for i, h in enumerate(headers) if "Test pack overview" in h)
        assert search_idx < overview_idx, headers


def _evidence_page_panel(base_dir: str) -> None:  # pragma: no cover - executed by AppTest
    from pathlib import Path

    from src.ui.ui_evidence import EvidenceViewer

    EvidenceViewer(Path(base_dir)).render()


# ---------------------------------------------------------------------------
# 1. Suite heatmap: failures shown, every layout drawn, circles count tests
# ---------------------------------------------------------------------------


class TestSuiteHeatmap:
    def test_products_heatmap_shows_the_failures_and_counts_tests(self, evidence_dir: Path) -> None:
        html = generate_suite_heatmap(evidence_dir=evidence_dir, page_url=PRODUCTS)

        # Failed 0 / Skipped 0 was the old lie: 1 failed check + 1 skipped test on this page.
        assert re.search(r"Passed: (\d+)", html).group(1) == "5"  # type: ignore[union-attr]
        assert re.search(r"After failure: (\d+)", html).group(1) == "2"  # type: ignore[union-attr]
        assert re.search(r"Failed: (\d+)", html).group(1) == "1"  # type: ignore[union-attr]
        assert re.search(r"Skipped: (\d+)", html).group(1) == "1"  # type: ignore[union-attr]
        assert "Tests that reached this page:</strong> 4 (passed 1, failed 2, skipped 1)" in html
        assert "<strong>Click, fill and check steps:</strong> 9 (7 shown as circles, 2 with no circle)" in html
        assert "Direct page opens:</strong> 4" in html
        assert "Screenshot 1 of 2" in html and "Screenshot 2 of 2" in html
        assert "evidence points" not in html
        assert "Steps with no position on the screenshot (2)" in html
        assert "p.text-center" in html
        assert "product list" in html

        # One block per document layout; both screenshots embedded, never dropped.
        assert html.count('class="suite-heatmap-layout"') == 2
        assert "1280x8729" in html and "1280x7813" in html
        assert html.count("data:image") == 2

        blocks = [json.loads(raw) for raw in re.findall(r"const aggregated = (.*?);\n", html, re.DOTALL)]
        assert len(blocks) == 2
        tall = next(b for b in blocks if any("text-center" in loc for e in b for loc in e["locators"]))
        assert len(tall) == 1
        # 3 assertions by ONE test on .text-center.title: 3 hits, 1 test.
        assert tall[0]["total"] == 3
        assert tall[0]["test_count"] == 1
        flat = blocks[0] if blocks[0] is not tall else blocks[1]
        button = next(e for e in flat if any("add-to-cart" in loc for loc in e["locators"]))
        # TC01.03 and TC01.04 both clicked data-product-id=1: 2 tests, 2 hits.
        assert button["test_count"] == 2
        assert button["total"] == 2

    def test_cart_heatmap_lists_the_failed_price_check(self, evidence_dir: Path) -> None:
        html = generate_suite_heatmap(evidence_dir=evidence_dir, page_url=CART)
        assert re.search(r"Passed: (\d+)", html).group(1) == "1"  # type: ignore[union-attr]
        assert re.search(r"After failure: (\d+)", html).group(1) == "1"  # type: ignore[union-attr]
        assert re.search(r"Failed: (\d+)", html).group(1) == "1"  # type: ignore[union-attr]
        assert "Steps with no position on the screenshot (1)" in html
        assert "Blue Top price" in html
        assert "Tests that reached this page:</strong> 1 (passed 0, failed 1, skipped 0)" in html

    def test_the_validator_certifies_the_fixture_heatmap(self, evidence_dir: Path) -> None:
        for url in (PRODUCTS, CART):
            errors = [i for i in validate_suite_heatmap(evidence_dir, url) if i.severity == "error"]
            assert errors == [], errors


# ---------------------------------------------------------------------------
# 2. Coverage: one story is one story; a skip is not covered
# ---------------------------------------------------------------------------


class TestCoverage:
    def test_one_run_is_one_story(self, evidence_dir: Path) -> None:
        stories = build_story_confidence(evidence_dir)
        assert len(stories) == 1, [s.story_ref for s in stories]
        story = stories[0]
        assert story.story_ref == "S01"
        assert story.level == "gap_open_question"  # the run has failures
        assert (story.passed_conditions, story.failed_conditions, story.skipped_conditions) == (1, 2, 1)
        counts = story_level_counts(stories)
        assert counts["confirmed"] == 0 and counts["gaps"] == 1 and counts["skipped"] == 0
        assert validate_story_confidence(evidence_dir) == []

    def test_a_skipped_only_story_is_not_covered(self, tmp_path: Path) -> None:
        evidence = tmp_path / "evidence"
        evidence.mkdir()
        source = FIXTURE / "runs" / RUN_ID / "evidence"
        skipped = next(source.glob("*tc01_02*.evidence.json"))
        shutil.copy(skipped, evidence / skipped.name)

        stories = build_story_confidence(evidence)
        assert len(stories) == 1
        assert stories[0].level == "skipped_not_covered"
        counts = story_level_counts(stories)
        assert counts["skipped"] == 1 and counts["unreviewed"] == 0 and counts["confirmed"] == 0
        assert validate_story_confidence(evidence) == []

    def test_the_confidence_chart_labels_say_what_they_mean(self) -> None:
        from src.heatmap_utils import StoryConfidence

        stories = [
            StoryConfidence("S01", "tester_confirmed", "#1D9E75", 1, 1, 0, 0),
            StoryConfidence("S02", "ai_covered_unreviewed", "#9FE1CB", 1, 1, 0, 0),
            StoryConfidence("S03", "skipped_not_covered", "#6B7280", 1, 0, 0, 1),
            StoryConfidence("S04", "gap_open_question", "#F09595", 1, 0, 1, 0),
        ]
        fig = build_confidence_heatmap(stories)
        annotation = " ".join(str(a.text) for a in fig.layout.annotations)
        raw_labels = getattr(fig.data[0], "labels", None)
        labels = " ".join(str(v) for v in (list(raw_labels) if raw_labels is not None else []))
        text = annotation + " " + labels
        assert "All Tests Passing" not in text
        assert "Click a block" not in text
        assert "Tester Confirmed" in text
        assert "Skipped (Not Covered)" in text
        assert "confirmed by a tester" in text


# ---------------------------------------------------------------------------
# 5. Coverage ring wording
# ---------------------------------------------------------------------------


class TestCoverageRing:
    def test_the_ring_slices_say_what_they_measure(self, evidence_dir: Path) -> None:
        from src.ui.ui_evidence import coverage_ring

        stories = build_story_confidence(evidence_dir)
        labels, values, _colors, caption = coverage_ring(stories, None)
        assert labels == ["Has failures", "Passed, not yet reviewed", "Skipped, not covered"]
        assert dict(zip(labels, values, strict=True))["Has failures"] == 1
        assert "Tester confirmed" not in labels and "Unreviewed" not in labels
        assert caption == ""

    def test_a_skipped_story_lands_in_the_skipped_slice(self, tmp_path: Path) -> None:
        from src.ui.ui_evidence import coverage_ring

        evidence = tmp_path / "evidence"
        evidence.mkdir()
        source = FIXTURE / "runs" / RUN_ID / "evidence"
        skipped = next(source.glob("*tc01_02*.evidence.json"))
        shutil.copy(skipped, evidence / skipped.name)

        labels, values, _colors, _caption = coverage_ring(build_story_confidence(evidence), None)
        split = dict(zip(labels, values, strict=True))
        assert split["Skipped, not covered"] == 1
        assert split["Passed, not yet reviewed"] == 0

    def test_a_loaded_plan_needs_no_no_plan_caption(self, evidence_dir: Path) -> None:
        from src.ui.ui_evidence import coverage_ring

        _labels, _values, _colors, caption = coverage_ring(build_story_confidence(evidence_dir), {"confirmed_ids": []})
        assert caption == "Tester confirmed = you signed this story off in the test plan."


# ---------------------------------------------------------------------------
# 3. Test durations: ordered, no invented starts, no fake total
# ---------------------------------------------------------------------------


class TestDurationsChart:
    def test_rows_follow_the_recorded_durations_longest_first(self, evidence_dir: Path) -> None:
        entries = load_gantt_entries(evidence_dir)
        assert len(entries) == 4
        rows, title = build_gantt_rows(entries)
        assert title == "Test durations"
        assert [row["Duration_Numeric"] for row in rows] == pytest.approx([18.425, 12.286, 11.194, 7.777], abs=0.001)
        assert "timeline" not in title.lower()

    def test_no_bar_starts_later_than_zero_and_no_total_is_claimed(self, evidence_dir: Path) -> None:
        entries = load_gantt_entries(evidence_dir)
        fig = build_gantt_chart(entries)
        title = str(fig.layout.title.text)
        assert title == "Test durations"
        assert "timeline" not in title.lower()
        assert "Test duration (seconds)" in str(fig.layout.xaxis.title.text)
        rendered: list[float] = []
        for trace in fig.data:
            base = getattr(trace, "base", None)
            assert base is None or all(abs(float(b)) < 1e-9 for b in base)
            rendered.extend(float(v) for v in trace.x)
        assert sum(rendered) == pytest.approx(sum(e.duration_s for e in entries), abs=0.001)
        assert validate_gantt_chart(entries) == []

    def test_summary_excludes_skipped_from_fastest_and_drops_the_unknown_clause(self, evidence_dir: Path) -> None:
        entries = load_gantt_entries(evidence_dir)
        fastest, slowest, coverage = build_gantt_summary_sentences(entries)
        assert "TC01.01" in fastest and "TC01.02" not in fastest
        assert "TC01.03" in slowest
        assert "unknown" not in coverage
        assert "4" in coverage
        _f, _s, with_total = build_gantt_summary_sentences(entries, total_expected=4)
        assert "4/4 tests (100%)" in with_total


# ---------------------------------------------------------------------------
# 4. Health Trend: dark-theme readable; one pass-rate definition
# ---------------------------------------------------------------------------


def _two_runs() -> list[Any]:
    from src.run_result_persistence import PersistedRunResult

    return [
        PersistedRunResult(
            run_id="20261216-133759-generate",
            test_package="package",
            results=[],
            total=4,
            passed=1,
            failed=2,
            skipped=1,
            errors=0,
            duration=61.75,
            raw_output="",
        ),
        PersistedRunResult(
            run_id="20261217-100000-generate",
            test_package="package",
            results=[],
            total=4,
            passed=4,
            failed=0,
            skipped=0,
            errors=0,
            duration=40.0,
            raw_output="",
        ),
    ]


class TestHealthTrend:
    def test_pass_rate_counts_skipped_in_the_denominator(self) -> None:
        assert pass_rate_percent(1, 2, 1, 0) == 25.0
        fig = build_run_history_chart(_two_runs(), include_flaky_markers=False)
        assert list(fig.data[1].y) == [25.0, 100.0]

    def test_the_chart_is_readable_on_the_dark_page(self) -> None:
        fig = build_run_history_chart(_two_runs(), include_flaky_markers=False)
        assert validate_run_history_chart_theme(fig) == []
        layout = fig.layout
        assert layout.plot_bgcolor in (None, "rgba(0,0,0,0)")
        assert layout.paper_bgcolor in (None, "rgba(0,0,0,0)")
        assert int(layout.margin.l) >= 20 and int(layout.margin.r) >= 20
        assert float(layout.xaxis.tickfont.size) >= 12
        assert float(layout.yaxis2.tickfont.size) >= 12

    def test_the_validator_catches_the_old_white_zero_margin_chart(self) -> None:
        fig = build_run_history_chart(_two_runs(), include_flaky_markers=False)
        fig.update_layout(plot_bgcolor="#ffffff", paper_bgcolor="#ffffff", margin={"l": 0, "r": 0})
        messages = [i.message for i in validate_run_history_chart_theme(fig)]
        assert any("near-white" in m for m in messages), messages
        assert any("clips" in m or "margin" in m for m in messages), messages


# ---------------------------------------------------------------------------
# 7. Validators catch the old lies
# ---------------------------------------------------------------------------


class TestValidatorsCatchTheOldBugs:
    def test_missing_failed_point_is_flagged(self, evidence_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import src.artifact_validation as validation

        real_points = validation._sidecar_points_for_page(evidence_dir, PRODUCTS)
        extra_failed = {
            "status": "failed",
            "arrival": False,
            "located": False,
            "x": None,
            "y": None,
            "label": "invented failure",
            "locator": "p.missing",
            "test_name": "test_x",
            "test_status": "failed",
        }
        monkeypatch.setattr(validation, "_sidecar_points_for_page", lambda _dir, _url: [*real_points, extra_failed])
        errors = [i for i in validate_suite_heatmap(evidence_dir, PRODUCTS) if i.severity == "error"]
        assert any("missing failed point" in e.message for e in errors), [e.message for e in errors]

    def test_a_dropped_layout_block_is_flagged(self, evidence_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import src.artifact_validation as validation

        real_generate = validation.generate_suite_heatmap

        def one_block_short(**kwargs: Any) -> str:
            html = real_generate(**kwargs)
            return html.replace('class="suite-heatmap-layout"', 'class="x"', 1)

        monkeypatch.setattr(validation, "generate_suite_heatmap", one_block_short)
        errors = [i for i in validate_suite_heatmap(evidence_dir, PRODUCTS) if i.severity == "error"]
        assert any("layout block is missing" in e.message for e in errors), [e.message for e in errors]

    def test_an_uncovered_skip_is_flagged(self, evidence_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import src.artifact_validation as validation
        from src.heatmap_utils import StoryConfidence

        monkeypatch.setattr(
            validation,
            "build_story_confidence",
            lambda _dir: [
                StoryConfidence(
                    story_ref="S01",
                    level="ai_covered_unreviewed",
                    color="#9FE1CB",
                    total_conditions_with_evidence=1,
                    passed_conditions=0,
                    failed_conditions=0,
                    skipped_conditions=1,
                )
            ],
        )
        errors = [i for i in validate_story_confidence(evidence_dir) if i.severity == "error"]
        assert any("not covered" in e.message for e in errors), [e.message for e in errors]

    def test_a_four_story_split_is_flagged(self, evidence_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import src.artifact_validation as validation
        from src.heatmap_utils import StoryConfidence

        four = [StoryConfidence(f"S0{i}", "ai_covered_unreviewed", "#9FE1CB", 1, 1, 0, 0) for i in (1, 2, 3, 4)]
        monkeypatch.setattr(validation, "build_story_confidence", lambda _dir: four)
        errors = [i for i in validate_story_confidence(evidence_dir) if i.severity == "error"]
        assert any("one run is one story" in e.message for e in errors), [e.message for e in errors]

    def test_an_invented_gantt_start_or_timeline_title_is_flagged(
        self, evidence_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import plotly.graph_objects as go

        import src.artifact_validation as validation

        def fake_chart(entries: Any, grouping_mode: Any = "condition_type", condition_meta: Any = None) -> Any:
            fig = go.Figure(
                go.Bar(
                    x=[2.0, 1.5],
                    y=["a", "b"],
                    base=[0.0, 2.0],
                )
            )
            fig.update_layout(title="Test Execution Timeline (Grouped by Condition Type)")
            return fig

        monkeypatch.setattr(validation, "build_gantt_chart", fake_chart)
        errors = [i for i in validate_gantt_chart(load_gantt_entries(evidence_dir)) if i.severity == "error"]
        messages = " | ".join(e.message for e in errors)
        assert "claims an execution timeline" in messages
        assert "invented start" in messages


# ---------------------------------------------------------------------------
# 2b. The marker injector tags one story per run
# ---------------------------------------------------------------------------


def test_injected_evidence_markers_tag_one_story_for_all_conditions() -> None:
    from src.orchestrator import TestOrchestrator
    from src.spec_analyzer import TestCondition

    def condition(cid: str) -> TestCondition:
        return TestCondition(
            id=cid, type="happy_path", text=f"text {cid}", expected="Meets acceptance criteria.", source="s"
        )

    code = "def test_01_a(page, evidence_tracker):\n    pass\n\ndef test_02_b(page, evidence_tracker):\n    pass\n"
    out = TestOrchestrator._inject_evidence_markers(code, [condition("TC01.01"), condition("TC01.02")])
    markers = re.findall(r'@pytest\.mark\.evidence\(condition_ref="([^"]+)", story_ref="([^"]+)"\)', out)
    assert [m[0] for m in markers] == ["TC01.01", "TC01.02"]
    assert {m[1] for m in markers} == {"S01"}, markers
