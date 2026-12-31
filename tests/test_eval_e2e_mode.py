"""j-0480 / t-2080: buyer-path e2e eval mode (--mode e2e).

Unit tests only: the real model is not called. The product path and product
execution are faked where needed; the plumbing (ui_pipeline invocation, product
package/evidence handling, metric scoring, product test-name mapping, SQLite
persistence, repeat groups and baseline comparison) is exercised for real.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_EVAL_DIR = Path(__file__).resolve().parent.parent / "scripts" / "eval"
sys.path.insert(0, str(_EVAL_DIR))

import eval_e2e  # noqa: E402
import eval_harness  # noqa: E402
from eval_e2e import E2EConfig, E2ERunner, compare_e2e_baseline, load_e2e_repeat_groups  # noqa: E402
from eval_metrics import HarnessReport, ResolutionResult, StoryResult  # noqa: E402
from eval_runner import (  # noqa: E402
    EvalRunner,
    load_eval_history,
    persist_policy_error,
    persist_results,
)
from golden_validator import (  # noqa: E402
    extract_locators_per_test,
    extract_test_function_count,
    map_product_tests_to_conditions,
    validate_story,
)

from src.pytest_output_parser import RunResult, TestResult  # noqa: E402
from src.spec_analyzer import TestCondition  # noqa: E402


def _golden() -> dict[str, Any]:
    return {
        "id": "eval-900",
        "site": "test_site",
        "base_url": "https://example.com",
        "user_story": "As a user I want to open the page and see prices.",
        "conditions": ["1. Open the page and see the heading", "2. Verify the price shows"],
        "golden_resolutions": [
            {
                "criterion_index": 0,
                "criterion_kind": "element",
                "placeholders": [
                    {
                        "action": "ASSERT",
                        "description": "heading",
                        "expected_locator": ".title",
                        "tolerance_selectors": [],
                        "target_page": "https://example.com",
                        "outcome_page": "https://example.com",
                    }
                ],
            },
            {
                "criterion_index": 1,
                "criterion_kind": "element",
                "placeholders": [
                    {
                        "action": "ASSERT",
                        "description": "price",
                        "expected_locator": "#price",
                        "tolerance_selectors": [],
                        "target_page": "https://example.com",
                        "outcome_page": "https://example.com",
                    }
                ],
            },
        ],
    }


def _write_dataset(tmp_path: Path, stories: dict[str, dict[str, Any]] | None = None) -> Path:
    dataset = tmp_path / "dataset"
    dataset.mkdir(exist_ok=True)
    for story_id, golden in (stories or {"eval-900": _golden()}).items():
        (dataset / f"{story_id}_test.json").write_text(json.dumps(golden), encoding="utf-8")
    return dataset


def _conditions() -> list[TestCondition]:
    return [
        TestCondition(
            id="TC01.01",
            type="happy_path",
            text="Open the page and see the heading",
            expected="heading visible",
            source="AC 1",
            intent="element_presence",
        ),
        TestCondition(
            id="TC01.02",
            type="happy_path",
            text="Verify the price shows",
            expected="price visible",
            source="AC 2",
            intent="element_presence",
        ),
    ]


def _product_code(price_locator: str = "#price") -> str:
    return (
        "import pytest\n"
        "from playwright.sync_api import Page\n\n"
        '@pytest.mark.evidence(condition_ref="TC01.01", story_ref="S01")\n'
        "def test_tc01_01_heading(page: Page, evidence_tracker):\n"
        "    evidence_tracker.assert_visible('.title', label='heading')\n\n"
        '@pytest.mark.evidence(condition_ref="TC01.02", story_ref="S01")\n'
        "def test_tc01_02_price(page: Page, evidence_tracker):\n"
        f"    evidence_tracker.assert_visible({price_locator!r}, label='price')\n"
    )


def _write_package(story_id: str, code: str, verdicts: list[dict[str, Any]] | None = None) -> tuple[Path, Path]:
    package = Path(os.environ["TANCAT_STORAGE_ROOT"]) / "runs" / f"run-{story_id}" / "package"
    package.mkdir(parents=True, exist_ok=True)
    test_file = package / f"test_{story_id}.py"
    test_file.write_text(code, encoding="utf-8")
    (package / "verification_strength.json").write_text(
        json.dumps({"verdicts": verdicts or []}, indent=2), encoding="utf-8"
    )
    (package / "coverage_summary.json").write_text(json.dumps({"tests": []}, indent=2), encoding="utf-8")
    return package, test_file


def _fake_product_runner(
    *,
    code: str | None = None,
    verdicts: list[dict[str, Any]] | None = None,
    calls: list[dict[str, Any]] | None = None,
) -> Any:
    async def _runner(golden: dict[str, Any], config: E2EConfig, session: Any) -> None:
        if calls is not None:
            calls.append({"golden": golden, "config": config})
        story_id = str(golden["id"])
        _, test_file = _write_package(story_id, code or _product_code(), verdicts)
        session.set("pipeline_conditions", _conditions())
        session.set("pipeline_saved_path", str(test_file))
        session.set("pipeline_results", code or _product_code())

    return _runner


def _fake_executor(outcomes: dict[str, str] | None = None, *, junit: bool = False) -> Any:
    outcomes = outcomes or {"test_tc01_01_heading": "passed", "test_tc01_02_price": "passed"}
    results = [
        TestResult(name=name, status=status, duration=0.5, error_message="", file_path="test_package.py")
        for name, status in outcomes.items()
    ]
    passed = sum(1 for value in outcomes.values() if value == "passed")
    failed = sum(1 for value in outcomes.values() if value == "failed")
    skipped = sum(1 for value in outcomes.values() if value == "skipped")
    counts = {
        "total": len(results),
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "errors": 0,
    }

    def _exec(package_dir: Path, config: E2EConfig) -> Any:
        if junit:
            report_dir = package_dir.parent / "report"
            report_dir.mkdir(parents=True, exist_ok=True)
            cases = []
            for name, status in outcomes.items():
                if status == "failed":
                    cases.append(f'<testcase name="{name}[chromium]"><failure message="x">x</failure></testcase>')
                elif status == "skipped":
                    cases.append(f'<testcase name="{name}[chromium]"><skipped message="x" /></testcase>')
                else:
                    cases.append(f'<testcase name="{name}[chromium]" />')
            (report_dir / "junit.xml").write_text(
                "<testsuites><testsuite>" + "".join(cases) + "</testsuite></testsuites>", encoding="utf-8"
            )
        run_result = RunResult(
            results=results,
            total=counts["total"],
            passed=counts["passed"],
            failed=counts["failed"],
            skipped=counts["skipped"],
            errors=counts["errors"],
            duration=1.25,
            raw_output="pytest summary",
        )
        return SimpleNamespace(run_result=run_result, display_output="pytest output", return_code=0)

    return _exec


def _preflight(config: E2EConfig) -> dict[str, Any]:
    return {
        "base_url": config.model_url,
        "origin": config.model_url,
        "backend": "fake",
        "models": ["fake-model"],
        "served_model": "fake-model",
        "props": {},
    }


def _fake_rag_preparer(golden: dict[str, Any], config: E2EConfig) -> dict[str, Any]:
    profile = eval_e2e.story_rag_profile(golden)
    if profile == "sample_docs":
        return {
            "profile": "sample_docs",
            "documents_ingested": True,
            "golden": 114,
            "docs": 80,
            "learned": 0,
            "total": 194,
            "rag_store": "bundled+sample_docs:114 golden + 80 docs",
            "seed_status": "seeded",
            "seed_golden": 114,
            "seed_docs": 35,
            "sample_md_chunks": 4,
            "sample_pdf_chunks": 41,
            "sample_chunks_added": 45,
            "sample_chunks_skipped": 0,
            "rag_enabled": True,
        }
    return {
        "profile": "bundled",
        "documents_ingested": False,
        "golden": 114,
        "docs": 35,
        "learned": 0,
        "total": 149,
        "rag_store": "bundled:114 golden + 35 docs",
        "seed_status": "seeded",
        "seed_golden": 114,
        "seed_docs": 35,
        "sample_md_chunks": 0,
        "sample_pdf_chunks": 0,
        "sample_chunks_added": 0,
        "sample_chunks_skipped": 0,
        "rag_enabled": True,
    }


def _config(tmp_path: Path, **overrides: Any) -> E2EConfig:
    values: dict[str, Any] = {
        "db_path": tmp_path / "run_results.sqlite",
        "run_group": "leg",
        "repeats": 1,
        "repeat_group": "base",
        "evidence_dir": tmp_path / "evidence",
        "work_root": tmp_path / "work",
        "provider": "openai-local",
        "model_name": "fake-model",
        "model_url": "http://127.0.0.1:8080/v1",
        "preflight": _preflight,
        "rag_preparer": _fake_rag_preparer,
    }
    if "dataset_dir" not in overrides:
        values["dataset_dir"] = _write_dataset(tmp_path)
    values.update(overrides)
    return E2EConfig(**values)


# ---------------------------------------------------------------------------
# Policy and test-name mapping
# ---------------------------------------------------------------------------


def test_e2e_is_model_bearing_for_persist_policy() -> None:
    assert persist_policy_error("e2e", no_persist=True, run_group="leg") is not None
    assert persist_policy_error("e2e", no_persist=False, run_group=None) is not None
    assert persist_policy_error("e2e", no_persist=False, run_group="leg") is None
    assert persist_policy_error("static", no_persist=True, run_group=None) is None


def test_cli_refuses_e2e_without_group_or_with_regenerate(capsys: pytest.CaptureFixture[str]) -> None:
    assert eval_harness.main(["run", "--mode", "e2e", "--no-persist"]) == 2
    assert "--no-persist" in capsys.readouterr().err
    assert eval_harness.main(["run", "--mode", "e2e"]) == 2
    assert "--run-group" in capsys.readouterr().err
    assert eval_harness.main(["run", "--mode", "e2e", "--run-group", "leg", "--regenerate"]) == 2
    assert "--regenerate" in capsys.readouterr().err


def test_product_test_names_map_by_condition_ref_not_numeric_regex() -> None:
    code = _product_code()
    assert extract_test_function_count(code) == 2
    per_test = extract_locators_per_test(code)
    assert [name for name, _ in per_test] == ["test_tc01_01_heading", "test_tc01_02_price"]
    conditions = [c.to_dict() for c in _conditions()]
    blocks, test_refs, condition_tests = map_product_tests_to_conditions(code, conditions)
    assert [block["name"] for block in blocks] == ["test_tc01_01_heading", "test_tc01_02_price"]
    assert test_refs == {"test_tc01_01_heading": "TC01.01", "test_tc01_02_price": "TC01.02"}
    assert condition_tests == {
        "TC01.01": ["test_tc01_01_heading"],
        "TC01.02": ["test_tc01_02_price"],
    }


def test_fresh_resolution_accuracy_and_false_positive_mapping_with_product_names() -> None:
    golden = _golden()
    code = _product_code(price_locator="#wrong-price")
    conditions = [c.to_dict() for c in _conditions()]
    verdicts = [
        {"test_name": "test_tc01_01_heading", "status": "verified_by_element", "checked": "'.title'"},
        {"test_name": "test_tc01_02_price", "status": "verified_by_element", "checked": "'#wrong-price'"},
    ]
    story = validate_story(
        code,
        golden,
        generation_duration_s=3.5,
        verdicts=verdicts,
        conditions=conditions,
        per_test_outcomes={"test_tc01_01_heading": "PASSED", "test_tc01_02_price": "PASSED"},
    )
    # One of two golden placeholders matched in fresh code; both tests passed,
    # one passed with a wrong locator -> one false positive under the gate-2 rule.
    assert len(story.resolutions) == 2
    assert sum(1 for item in story.resolutions if item.matched) == 1
    assert HarnessReport(stories=[story]).resolution_accuracy() == pytest.approx(50.0)
    assert story.tests_generated == 2
    assert story.conditions_total == 2
    assert story.conditions_covered == 2
    assert story.criterion_test_names == ["test_tc01_01_heading", "test_tc01_02_price"]
    assert story.criterion_outcomes == ["PASSED", "PASSED"]
    from eval_metrics import count_false_greens

    # One matched criterion is verified; the wrong-locator passed test is one false positive.
    assert count_false_greens(story, code, {"test_tc01_01_heading": "PASSED", "test_tc01_02_price": "PASSED"}, 2) == 1


# ---------------------------------------------------------------------------
# Product path invocation, package/evidence, persistence and repeats
# ---------------------------------------------------------------------------


def test_e2e_runner_calls_real_ui_pipeline_entry_and_persists_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dataset = _write_dataset(tmp_path)
    calls: list[dict[str, Any]] = []

    async def fake_run_pipeline(**kwargs: Any) -> None:
        calls.append(kwargs)
        session = kwargs["session"]
        story_id = str(kwargs["user_story"]).split()[0] if False else "eval-900"
        _, test_file = _write_package(
            story_id,
            _product_code(),
            [
                {"test_name": "test_tc01_01_heading", "status": "verified_by_element", "checked": "'.title'"},
                {"test_name": "test_tc01_02_price", "status": "verified_by_element", "checked": "'#price'"},
            ],
        )
        session.set("pipeline_conditions", _conditions())
        session.set("pipeline_saved_path", str(test_file))
        session.set("pipeline_results", _product_code())

    monkeypatch.setattr("src.ui_pipeline.run_pipeline", fake_run_pipeline)
    config = _config(
        tmp_path,
        dataset_dir=dataset,
        product_runner=None,
        executor=_fake_executor(junit=True),
    )
    # Test the real default_product_runner -> ui_pipeline.run_pipeline call.
    engine = E2ERunner(config, executor=_fake_executor(junit=True))
    report = engine.run(persist=True)
    assert len(calls) == 1
    assert calls[0]["criteria"] == "1. Open the page and see the heading\n2. Verify the price shows"
    assert calls[0]["target_urls"] == ["https://example.com"]
    assert calls[0]["provider"] == "openai-local"
    assert calls[0]["pom_mode"] is False
    assert calls[0]["consent_mode"] == "auto-dismiss"
    assert report.total_tests_generated == 2
    assert report.total_conditions == 2
    assert report.total_conditions_covered == 2
    assert report.total_tests_executed == 2
    story = report.stories[0]
    assert story.e2e_status == "ok"
    assert story.tests_count_source == "junit"
    assert story.tests_collected == 2
    assert story.execution_duration_s >= 0.0

    rows = load_eval_history(config.db_path)
    assert len(rows) == 1
    row = rows[0]
    assert row["mode"] == "e2e"
    assert row["generation_mode"] == "product-path"
    assert row["pipeline"] == "linear"
    assert row["run_group"] == "leg"
    assert row["conditions_total"] == 2
    assert row["conditions_covered"] == 2
    assert row["tests_generated"] == 2
    assert row["tests_failed"] == 0
    assert row["tests_errors"] == 0
    assert row["execution_duration_s"] is not None
    settings = json.loads(row["run_settings"])
    assert settings["repeat_group"] == "base"
    assert settings["repeat_index"] == 1
    assert settings["product_path"] == "ui_pipeline"
    assert settings["temperature_sent"] == pytest.approx(0.0)

    conn = sqlite3.connect(str(config.db_path))
    try:
        criteria = conn.execute("SELECT placeholder, outcome, matched FROM eval_criteria ORDER BY id").fetchall()
    finally:
        conn.close()
    assert len(criteria) == 2
    assert [item[1] for item in criteria] == ["PASSED", "PASSED"]
    assert all(item[2] == 1 for item in criteria)
    # Evidence keeps per-story conditions, generation verdicts and outcomes.
    evidence = tmp_path / "evidence"
    assert (evidence / "e2e" / "eval-900" / "conditions.json").is_file()
    assert (evidence / "e2e" / "eval-900" / "verification_generation.json").is_file()
    assert (evidence / "e2e" / "eval-900" / "outcome.json").is_file()
    assert (evidence / "emitted" / "test_eval_900.py").is_file()
    assert (evidence / "junit" / "test_eval-900.xml").is_file()
    assert (evidence / "manifest.json").is_file()


def test_e2e_repeat_flag_writes_separate_legs_and_repeat_settings(tmp_path: Path) -> None:
    config = _config(tmp_path, repeats=2, run_group="leg", repeat_group="base")
    calls: list[str] = []

    def product(golden: dict[str, Any], cfg: E2EConfig, session: Any) -> None:
        calls.append(str(golden["id"]))
        _, test_file = _write_package(str(golden["id"]), _product_code())
        session.set("pipeline_conditions", _conditions())
        session.set("pipeline_saved_path", str(test_file))

    engine = E2ERunner(
        config,
        product_runner=product,
        executor=_fake_executor({"test_tc01_01_heading": "passed", "test_tc01_02_price": "failed"}),
    )
    engine.run(persist=True)
    assert calls == ["eval-900", "eval-900"]
    assert len(engine.reports) == 2
    assert len(engine.evidence_dirs) == 2
    summary = engine.render_repeat_summary()
    assert "repeats: 2" in summary
    assert "median" in summary and "range" in summary

    rows = load_eval_history(config.db_path)
    assert sorted(row["run_group"] for row in rows) == ["leg-r1", "leg-r2"]
    indexes = []
    for row in rows:
        settings = json.loads(row["run_settings"])
        assert settings["repeat_group"] == "base"
        indexes.append(settings["repeat_index"])
        assert row["mode"] == "e2e"
        assert row["tests_generated"] == 2
        assert row["tests_failed"] == 1
    assert sorted(indexes) == [1, 2]
    groups = load_e2e_repeat_groups(config.db_path)
    assert set(groups) == {"base"}
    assert len(groups["base"]) == 2


def test_e2e_generation_error_is_recorded_not_zeroed(tmp_path: Path) -> None:
    def broken_product(golden: dict[str, Any], cfg: E2EConfig, session: Any) -> None:
        raise RuntimeError("model exploded")

    config = _config(tmp_path)
    engine = E2ERunner(config, product_runner=broken_product, executor=_fake_executor())
    report = engine.run(persist=True)
    story = report.stories[0]
    assert story.e2e_status == "generation_error"
    assert "model exploded" in story.e2e_error
    assert engine.failures
    row = load_eval_history(config.db_path)[0]
    assert row["mode"] == "e2e"
    raw = json.loads(row["raw_report"])["stories"][0]
    assert raw["e2e_status"] == "generation_error"
    assert raw["tests_executed"] == 0


def test_e2e_package_missing_is_recorded_with_its_own_status(tmp_path: Path) -> None:
    def no_package(golden: dict[str, Any], cfg: E2EConfig, session: Any) -> None:
        session.set("pipeline_saved_path", str(tmp_path / "missing" / "package" / "test_eval_900.py"))

    config = _config(tmp_path)
    engine = E2ERunner(config, product_runner=no_package, executor=_fake_executor())
    report = engine.run(persist=True)
    story = report.stories[0]
    assert story.e2e_status == eval_e2e.E2E_PACKAGE_MISSING == "package_missing"
    assert "package" in story.e2e_error.lower()
    assert engine.failures
    row = load_eval_history(config.db_path)[0]
    raw = json.loads(row["raw_report"])["stories"][0]
    assert raw["e2e_status"] == "package_missing"
    assert raw["tests_executed"] == 0
    outcome = json.loads((tmp_path / "evidence" / "e2e" / "eval-900" / "outcome.json").read_text(encoding="utf-8"))
    assert outcome["e2e_status"] == "package_missing"
    assert (tmp_path / "evidence" / "junit" / "test_eval-900.xml").is_file()


def test_e2e_package_dir_missing_when_saved_path_not_recorded(tmp_path: Path) -> None:
    def no_saved_path(golden: dict[str, Any], cfg: E2EConfig, session: Any) -> None:
        session.set("pipeline_results", _product_code())

    config = _config(tmp_path)
    engine = E2ERunner(config, product_runner=no_saved_path, executor=_fake_executor())
    report = engine.run(persist=True)
    assert report.stories[0].e2e_status == "package_missing"


def test_e2e_executor_error_is_recorded_as_run_error(tmp_path: Path) -> None:
    def broken_executor(package_dir: Path, config: E2EConfig) -> Any:
        raise RuntimeError("pytest crashed")

    config = _config(tmp_path)
    engine = E2ERunner(config, product_runner=_fake_product_runner(), executor=broken_executor)
    report = engine.run(persist=True)
    story = report.stories[0]
    assert story.e2e_status == eval_e2e.E2E_RUN_ERROR == "run_error"
    assert "pytest crashed" in story.e2e_error
    assert engine.failures
    row = load_eval_history(config.db_path)[0]
    raw = json.loads(row["raw_report"])["stories"][0]
    assert raw["e2e_status"] == "run_error"
    assert raw["tests_executed"] == 0


def test_e2e_preflight_model_unavailable_is_recorded_not_raised(tmp_path: Path) -> None:
    def no_model(config: E2EConfig) -> dict[str, Any]:
        raise eval_e2e.E2EModelUnavailableError("no local model answered at 127.0.0.1:8080")

    config = _config(tmp_path)
    engine = E2ERunner(
        config,
        product_runner=_fake_product_runner(),
        executor=_fake_executor(),
        preflight=no_model,
    )
    report = engine.run(persist=True)
    story = report.stories[0]
    assert story.e2e_status == eval_e2e.E2E_MODEL_UNAVAILABLE == "model_unavailable"
    assert "no local model" in story.e2e_error
    assert engine.failures
    row = load_eval_history(config.db_path)[0]
    assert row["mode"] == "e2e"
    raw = json.loads(row["raw_report"])["stories"][0]
    assert raw["e2e_status"] == "model_unavailable"
    outcome = json.loads((tmp_path / "evidence" / "e2e" / "eval-900" / "outcome.json").read_text(encoding="utf-8"))
    assert outcome["e2e_status"] == "model_unavailable"


def test_eval_runner_run_e2e_uses_eval_e2e_bridge(tmp_path: Path) -> None:
    """The unified EvalRunner.run(mode='e2e') enters the product-path driver."""
    dataset = _write_dataset(tmp_path)
    runner = EvalRunner(
        dataset_dir=dataset,
        code_dir=tmp_path,
        db_path=tmp_path / "runs.sqlite",
        evidence_dir=None,
        run_group="leg",
        e2e_repeats=1,
        e2e_repeat_group="base",
        e2e_provider="openai-local",
        e2e_model_name="fake-model",
        e2e_work_root=tmp_path / "work",
    )
    # Inject fakes into the engine created by the bridge.
    original_init = eval_e2e.E2ERunner.__init__

    def patched_init(self: E2ERunner, config: E2EConfig, **kwargs: Any) -> None:
        kwargs.setdefault("product_runner", _fake_product_runner())
        kwargs.setdefault("executor", _fake_executor())
        kwargs.setdefault("preflight", _preflight)
        kwargs.setdefault("rag_preparer", _fake_rag_preparer)
        original_init(self, config, **kwargs)

    import pytest as _pytest

    mp = _pytest.MonkeyPatch()
    mp.setattr(eval_e2e.E2ERunner, "__init__", patched_init)
    try:
        report = runner.run(mode="e2e", persist=True)
    finally:
        mp.undo()
    assert report.stories[0].story_id == "eval-900"
    assert runner.e2e_runner is not None
    assert load_eval_history(tmp_path / "runs.sqlite")[0]["mode"] == "e2e"


# ---------------------------------------------------------------------------
# Baseline definition and comparison
# ---------------------------------------------------------------------------


def _base_story(
    *,
    matched: bool = True,
    outcome: str = "PASSED",
    false_positives: int = 0,
    conditions_covered: int = 2,
    tests_generated: int = 2,
) -> StoryResult:
    resolutions = [
        ResolutionResult(
            action="ASSERT",
            description="heading",
            expected_locator=".title",
            tolerance_selectors=[],
            generated_locator=".title" if matched else "#wrong",
            matched=matched,
            criterion_index=0,
            verification="golden" if matched else "unverified",
            gate2_verified=matched,
        ),
        ResolutionResult(
            action="ASSERT",
            description="price",
            expected_locator="#price",
            tolerance_selectors=[],
            generated_locator="#price",
            matched=True,
            criterion_index=1,
            verification="golden",
            gate2_verified=True,
        ),
    ]
    return StoryResult(
        story_id="eval-900",
        site="test_site",
        total_criteria=2,
        criteria_with_skeletons=conditions_covered,
        resolutions=resolutions,
        tests_executed=2,
        tests_passed=2 if outcome == "PASSED" else 1,
        tests_failed=0 if outcome == "PASSED" else 1,
        tests_skipped=0,
        tests_errors=0,
        tests_false_positive=false_positives,
        generation_duration_s=10.0,
        execution_duration_s=5.0,
        conditions_total=2,
        conditions_covered=conditions_covered,
        tests_generated=tests_generated,
        criterion_test_names=["test_tc01_01_heading", "test_tc01_02_price"],
        criterion_outcomes=[outcome, "PASSED"],
        e2e_status="ok",
    )


def _seed_repeat_group(
    db_path: Path,
    repeat_group: str,
    repeat_index: int,
    *,
    story: StoryResult | None = None,
    model: str = "qwen-test",
    dataset_key_value: str = "1:abc123",
    dataset_size: int = 2,
    provider: str = "openai-local",
    server_defaults: str = '{"build_info":"b1"}',
) -> None:
    code = _product_code()
    settings = {
        "mode": "e2e",
        "product_path": "ui_pipeline",
        "repeat_group": repeat_group,
        "repeat_index": repeat_index,
        "repeats": 3,
        "consent_mode": "auto-dismiss",
        "pytest_timeout": 700.0,
        "model_url": "http://127.0.0.1:8080/v1",
        "temperature_sent": 0.0,
        "thinking": "off",
        "server_defaults": server_defaults,
    }
    persist_results(
        db_path,
        [story or _base_story()],
        "e2e",
        pipeline="linear",
        generation_mode="product-path",
        rag_enabled=True,
        pom_mode=False,
        provider=provider,
        model=model,
        git_commit="abc1234",
        temperature_sent=0.0,
        server_defaults=server_defaults,
        thinking="off",
        code_map={"eval-900": code},
        outcomes={"eval-900": {"test_tc01_01_heading": "PASSED", "test_tc01_02_price": "PASSED"}},
        run_group=f"{repeat_group}-r{repeat_index}" if repeat_index else repeat_group,
        dataset_key=dataset_key_value,
        dataset_size=dataset_size,
        rag_store="bundled",
        run_settings=json.dumps(settings),
    )


def test_e2e_baseline_compare_summarises_repeats_and_flags_regressions(tmp_path: Path) -> None:
    db = tmp_path / "runs.sqlite"
    for index in (1, 2, 3):
        _seed_repeat_group(db, "e2e-base", index, story=_base_story())
    _seed_repeat_group(db, "e2e-candidate", 1, story=_base_story(outcome="FAILED"))

    result = compare_e2e_baseline(db, "e2e-base", "e2e-candidate")
    assert result["comparable"] is True
    assert result["exit"] == 2
    assert result["baseline"]["repeats"] == 3
    assert result["baseline"]["median"]["criteria_coverage_pct"] == pytest.approx(100.0)
    assert result["baseline"]["median"]["resolution_accuracy"] == pytest.approx(100.0)
    assert any("criterion regressed" in item for item in result["regressions"])
    assert "COMPARABLE: same dataset" in result["text"]
    assert "E2E BASELINE COMPARISON" in result["text"]


def test_e2e_baseline_compare_requires_three_repeats_and_matching_settings(tmp_path: Path) -> None:
    db = tmp_path / "runs.sqlite"
    for index in (1, 2):
        _seed_repeat_group(db, "short-base", index)
    _seed_repeat_group(db, "cand", 1)
    result = compare_e2e_baseline(db, "short-base", "cand")
    assert result["comparable"] is False
    assert result["exit"] == 6
    assert "needs 3" in result["why"]

    for index in (1, 2, 3):
        _seed_repeat_group(db, "base", index)
    _seed_repeat_group(db, "other-model", 1, model="different-model")
    mismatch = compare_e2e_baseline(db, "base", "other-model")
    assert mismatch["comparable"] is False
    assert "model" in mismatch["why"]

    _seed_repeat_group(db, "other-dataset", 1, dataset_key_value="1:zzz999")
    bad_dataset = compare_e2e_baseline(db, "base", "other-dataset")
    assert bad_dataset["comparable"] is False
    assert "dataset" in bad_dataset["why"]


def test_e2e_baseline_flags_false_positive_and_coverage_drops(tmp_path: Path) -> None:
    db = tmp_path / "runs.sqlite"
    for index in (1, 2, 3):
        _seed_repeat_group(db, "base", index, story=_base_story())
    _seed_repeat_group(db, "cand", 1, story=_base_story(false_positives=1, conditions_covered=1, tests_generated=1))
    result = compare_e2e_baseline(db, "base", "cand")
    assert result["comparable"] is True
    joined = "\n".join(result["regressions"])
    assert "false positives increased" in joined
    assert "criteria_coverage_pct fell below baseline min" in joined
    assert "tests_generated fell below baseline min" in joined


def test_e2e_compare_cli_prints_and_returns_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "runs.sqlite"
    for index in (1, 2, 3):
        _seed_repeat_group(db, "base", index)
    _seed_repeat_group(db, "cand", 1)
    rc = eval_harness.main(["e2e-compare", "base", "cand", "--db", str(db)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "E2E BASELINE COMPARISON" in out
    assert "COMPARABLE: same dataset" in out


def test_e2e_compare_cli_without_db_uses_storage_resolver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "run_results.sqlite"
    seen: list[str | None] = []

    def fake_resolver(explicit: str | None = None) -> Path:
        seen.append(explicit)
        return db

    monkeypatch.setattr(eval_harness, "_resolve_db_path", fake_resolver)
    rc = eval_harness.main(["e2e-compare", "base", "cand"])
    assert seen == [None]
    assert rc == 6
    assert "NOT COMPARABLE" in capsys.readouterr().out


def test_e2e_compare_cli_fresh_storage_root_does_not_create_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fresh_root = tmp_path / "fresh_storage"
    fresh_root.mkdir()
    monkeypatch.setenv("TANCAT_STORAGE_ROOT", str(fresh_root))
    monkeypatch.setenv("AITEST_STORAGE_ROOT", str(fresh_root))
    monkeypatch.setenv("TANCAT_WORKSPACE", "default")
    from src import storage as storage_mod

    storage_mod.reset_storage()
    expected_db = fresh_root / "evidence" / "run_results.sqlite"
    assert not expected_db.parent.exists()
    try:
        rc = eval_harness.main(["e2e-compare", "base", "cand"])
    finally:
        storage_mod.reset_storage()
    captured = capsys.readouterr()
    assert rc == 6
    assert "NOT COMPARABLE" in captured.out
    assert str(expected_db) in captured.out
    assert not expected_db.exists()
    assert not expected_db.parent.exists()


def test_cli_run_e2e_with_fake_product_path_writes_tables_and_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dataset = _write_dataset(tmp_path)
    db = tmp_path / "evidence" / "run_results.sqlite"
    db.parent.mkdir(parents=True)
    evidence = tmp_path / "ev"

    original_init = eval_e2e.E2ERunner.__init__

    def patched_init(self: E2ERunner, config: E2EConfig, **kwargs: Any) -> None:
        kwargs.setdefault("product_runner", _fake_product_runner())
        kwargs.setdefault("executor", _fake_executor(junit=True))
        kwargs.setdefault("preflight", _preflight)
        kwargs.setdefault("rag_preparer", _fake_rag_preparer)
        original_init(self, config, **kwargs)

    monkeypatch.setattr(eval_e2e.E2ERunner, "__init__", patched_init)
    rc = eval_harness.main(
        [
            "run",
            "--mode",
            "e2e",
            "--dataset",
            str(dataset),
            "--run-group",
            "cli-leg",
            "--repeats",
            "1",
            "--db",
            str(db),
            "--evidence-dir",
            str(evidence),
            "--log",
            str(tmp_path / "run.log"),
            "--pytest-timeout",
            "30",
        ]
    )
    assert rc == 0, capsys.readouterr().err
    out = capsys.readouterr().out
    assert "E2E product path" in out
    rows = load_eval_history(db)
    assert len(rows) == 1 and rows[0]["mode"] == "e2e" and rows[0]["run_group"] == "cli-leg"
    assert (evidence / "manifest.json").is_file()


def test_cli_run_e2e_preflight_unavailable_records_status_and_exits_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dataset = _write_dataset(tmp_path)
    db = tmp_path / "evidence" / "run_results.sqlite"
    db.parent.mkdir(parents=True)
    evidence = tmp_path / "ev"

    def no_model(config: E2EConfig) -> dict[str, Any]:
        raise eval_e2e.E2EModelUnavailableError("no local model answered")

    original_init = eval_e2e.E2ERunner.__init__

    def patched_init(self: E2ERunner, config: E2EConfig, **kwargs: Any) -> None:
        kwargs.setdefault("product_runner", _fake_product_runner())
        kwargs.setdefault("executor", _fake_executor(junit=True))
        kwargs.setdefault("preflight", no_model)
        kwargs.setdefault("rag_preparer", _fake_rag_preparer)
        original_init(self, config, **kwargs)

    monkeypatch.setattr(eval_e2e.E2ERunner, "__init__", patched_init)
    rc = eval_harness.main(
        [
            "run",
            "--mode",
            "e2e",
            "--dataset",
            str(dataset),
            "--run-group",
            "cli-nomodel",
            "--repeats",
            "1",
            "--db",
            str(db),
            "--evidence-dir",
            str(evidence),
            "--log",
            str(tmp_path / "run.log"),
        ]
    )
    assert rc == 3
    captured = capsys.readouterr()
    assert "PARTIAL RUN" in captured.err
    rows = load_eval_history(db)
    assert len(rows) == 1 and rows[0]["mode"] == "e2e"
    raw = json.loads(rows[0]["raw_report"])["stories"][0]
    assert raw["e2e_status"] == "model_unavailable"
    assert (evidence / "manifest.json").is_file()


# ---------------------------------------------------------------------------
# Customer RAG preparation (t-2092)
# ---------------------------------------------------------------------------


class _FakeRagStore:
    def __init__(self, golden: int = 0, docs: int = 0) -> None:
        self.golden = golden
        self.docs = docs
        self.added: list[Any] = []

    def counts_by_type(self) -> dict[str, int]:
        return {"golden": self.golden, "doc": self.docs, "learned": 0, "total": self.golden + self.docs}

    def add_docs(self, chunks: list[Any]) -> tuple[int, int]:
        self.added.extend(chunks)
        self.docs += len(chunks)
        return len(chunks), 0


def test_prepare_story_rag_default_seeds_bundled_only() -> None:
    store = _FakeRagStore()
    seed_calls: list[Any] = []

    def fake_seed(*, store: Any = None) -> dict[str, Any]:
        seed_calls.append(store)
        store.golden = 113
        store.docs = 35
        return {"status": "seeded", "golden": 113, "docs": 35}

    def should_not_load(_path: Path) -> list[Any]:
        raise AssertionError("sample docs must not be loaded for a no-document story")

    info = eval_e2e.prepare_story_rag(
        _golden(),
        store=store,
        seed_fn=fake_seed,
        load_markdown_fn=should_not_load,
        ingest_pdf_fn=should_not_load,
    )
    assert seed_calls == [store]
    assert info["profile"] == "bundled"
    assert info["documents_ingested"] is False
    assert info["golden"] == 113 and info["docs"] == 35
    assert info["seed_status"] == "seeded"
    assert info["rag_store"] == "bundled:113 golden + 35 docs"
    assert info["sample_md_chunks"] == 0 and info["sample_pdf_chunks"] == 0
    assert store.added == []
    assert isinstance(info["rag_enabled"], bool)


def test_prepare_story_rag_eval_005_ingests_sample_pdf_and_markdown_through_product_path(
    tmp_path: Path,
) -> None:
    golden = {**_golden(), "id": "eval-005", "site": "lv_insurance"}
    store = _FakeRagStore()
    calls: list[tuple[str, Path]] = []

    def fake_seed(*, store: Any = None) -> dict[str, Any]:
        store.golden = 114
        store.docs = 35
        return {"status": "seeded", "golden": 114, "docs": 35}

    def fake_load_md(path: Path) -> list[str]:
        calls.append(("markdown", Path(path)))
        return ["certificate-md", "schedule-md"]

    def fake_ingest_pdf(path: Path) -> list[str]:
        calls.append(("pdf", Path(path)))
        return ["policy-pdf-1", "policy-pdf-2"]

    sample_dir = tmp_path / "sample_docs"
    info = eval_e2e.prepare_story_rag(
        golden,
        store=store,
        seed_fn=fake_seed,
        load_markdown_fn=fake_load_md,
        ingest_pdf_fn=fake_ingest_pdf,
        sample_docs_dir=sample_dir,
    )
    assert calls == [("markdown", sample_dir), ("pdf", sample_dir)]
    assert store.added == ["certificate-md", "schedule-md", "policy-pdf-1", "policy-pdf-2"]
    assert info["profile"] == "sample_docs"
    assert info["documents_ingested"] is True
    assert info["golden"] == 114 and info["docs"] == 39
    assert info["sample_md_chunks"] == 2 and info["sample_pdf_chunks"] == 2
    assert info["sample_chunks_added"] == 4 and info["sample_chunks_skipped"] == 0
    assert info["rag_store"] == "bundled+sample_docs:114 golden + 39 docs"


def test_e2e_records_measured_rag_store_and_doc_chunk_retrieval_for_eval_005(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_ENABLED", "0")
    dataset = _write_dataset(
        tmp_path,
        {
            "eval-900": _golden(),
            "eval-005": {**_golden(), "id": "eval-005", "site": "lv_insurance"},
        },
    )
    env_seen: list[dict[str, str]] = []

    def product(golden: dict[str, Any], cfg: E2EConfig, session: Any) -> None:
        story_id = str(golden["id"])
        env_seen.append(
            {
                "story_id": story_id,
                "RAG_ENABLED": os.environ.get("RAG_ENABLED", ""),
                "RAG_GOLDEN": os.environ.get("RAG_GOLDEN", ""),
                "RAG_DOC_CHUNKS": os.environ.get("RAG_DOC_CHUNKS", ""),
                "AI059_DISABLE_AUTO_LEARN": os.environ.get("AI059_DISABLE_AUTO_LEARN", ""),
                "diagnostics_path": os.environ.get("AI059_RAG_DIAGNOSTICS_PATH", ""),
            }
        )
        _, test_file = _write_package(story_id, _product_code())
        session.set("pipeline_conditions", _conditions())
        session.set("pipeline_saved_path", str(test_file))
        session.set("pipeline_results", _product_code())
        if story_id == "eval-005":
            diag_path = Path(os.environ["AI059_RAG_DIAGNOSTICS_PATH"])
            diag_path.write_text(
                json.dumps(
                    {
                        "action": "ASSERT",
                        "description": "policy price",
                        "results": [
                            {"source": "doc", "description": "policy wording"},
                            {"source": "golden", "description": "price"},
                        ],
                    }
                )
                + "\n",
                encoding="utf-8",
            )

    config = _config(
        tmp_path,
        dataset_dir=dataset,
        rag_preparer=_fake_rag_preparer,
        rag_store="declared-stale",
    )
    engine = E2ERunner(config, product_runner=product, executor=_fake_executor(junit=True))
    report = engine.run(persist=True)
    assert os.environ.get("RAG_ENABLED") == "0"
    assert len(report.stories) == 2
    assert all(story.e2e_status == "ok" for story in report.stories)
    assert len(env_seen) == 2
    for seen in env_seen:
        assert seen["RAG_ENABLED"] == "1"
        assert seen["RAG_GOLDEN"] == "1"
        assert seen["RAG_DOC_CHUNKS"] == "1"
        assert seen["AI059_DISABLE_AUTO_LEARN"] == "0"
        assert seen["diagnostics_path"].endswith("rag_diagnostics.ndjson")

    rows = load_eval_history(config.db_path)
    assert len(rows) == 2
    assert {row["story_id"] for row in rows} == {"eval-900", "eval-005"}
    row = rows[0]
    assert row["mode"] == "e2e"
    assert row["rag_enabled"] == 1
    rag_store = row["rag_store"]
    assert all(other["rag_store"] == rag_store for other in rows)
    assert rag_store != "declared-stale"
    assert "bundled:114 golden + 35 docs" in rag_store
    assert "bundled+sample_docs:114 golden + 80 docs" in rag_store
    assert "eval-005" in rag_store

    settings = json.loads(row["run_settings"])
    assert settings["rag_store"] == rag_store
    assert settings["rag_store_declared"] == "declared-stale"
    assert settings["rag_enabled"] is True
    prep = settings["rag_prep"]
    assert prep["eval-900"]["profile"] == "bundled"
    assert prep["eval-900"]["documents_ingested"] is False
    assert prep["eval-005"]["profile"] == "sample_docs"
    assert prep["eval-005"]["documents_ingested"] is True
    assert prep["eval-005"]["rag_store"] == "bundled+sample_docs:114 golden + 80 docs"
    assert prep["eval-005"]["doc_chunks_retrieved"] == 1
    assert prep["eval-005"]["doc_retrieved"] is True
    assert prep["eval-900"]["doc_chunks_retrieved"] == 0
    assert prep["eval-900"]["doc_retrieved"] is False
    assert settings["doc_chunks_retrieved"]["eval-005"] == 1
    assert settings["doc_chunks_retrieved"]["eval-900"] == 0
    assert settings["rag_doc_retrieval"]["eval-005"]["doc_retrieved"] is True
    assert settings["rag_doc_retrieval"]["eval-900"]["doc_retrieved"] is False

    evidence = config.evidence_dir
    assert evidence is not None
    rag_005 = json.loads((evidence / "e2e" / "eval-005" / "rag.json").read_text(encoding="utf-8"))
    rag_900 = json.loads((evidence / "e2e" / "eval-900" / "rag.json").read_text(encoding="utf-8"))
    assert rag_005["profile"] == "sample_docs"
    assert rag_005["doc_chunks_retrieved"] == 1
    assert rag_005["doc_retrieved"] is True
    assert rag_900["profile"] == "bundled"
    assert rag_900["doc_chunks_retrieved"] == 0
    assert rag_900["doc_retrieved"] is False


# ---------------------------------------------------------------------------
# Per-story mock server management (t-2096)
# ---------------------------------------------------------------------------


def test_e2e_build_mock_dirs_maps_declared_and_legacy_mock_stories(tmp_path: Path) -> None:
    dataset = _write_dataset(
        tmp_path,
        {
            "eval-021": {
                **_golden(),
                "id": "eval-021",
                "site": "mock_a",
                "base_url": "http://localhost:8781/index.html",
                "mock_dir": "mock_sites/banking",
            },
            "eval-022": {
                **_golden(),
                "id": "eval-022",
                "site": "lv_insurance",
                "base_url": "http://localhost:8781/generated_tests/mock_insurance_site.html",
            },
            "eval-023": {
                **_golden(),
                "id": "eval-023",
                "site": "live_site",
                "base_url": "https://example.com",
            },
        },
    )
    config = _config(tmp_path, dataset_dir=dataset)
    engine = E2ERunner(
        config,
        product_runner=_fake_product_runner(),
        executor=_fake_executor(),
    )
    dirs = engine._build_mock_dirs(repo_root=tmp_path)
    assert dirs == {
        "eval-021": str((tmp_path / "mock_sites" / "banking").resolve()),
        "eval-022": str(tmp_path.resolve()),
    }


def test_e2e_mock_server_swaps_between_story_dirs_and_stops_at_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dataset = _write_dataset(
        tmp_path,
        {
            "eval-021": {
                **_golden(),
                "id": "eval-021",
                "site": "mock_a",
                "base_url": "http://localhost:8781/index.html",
                "mock_dir": "mock_sites/a",
            },
            "eval-022": {
                **_golden(),
                "id": "eval-022",
                "site": "mock_a2",
                "base_url": "http://localhost:8781/index.html",
                "mock_dir": "mock_sites/a",
            },
            "eval-023": {
                **_golden(),
                "id": "eval-023",
                "site": "mock_b",
                "base_url": "http://localhost:8781/index.html",
                "mock_dir": "mock_sites/b",
            },
        },
    )
    started: list[tuple[int, str]] = []
    stopped: list[str] = []

    class _FakeMockServer:
        def __init__(self, port: int, directory: str) -> None:
            self.port = port
            self.directory = directory

        @classmethod
        def start(cls, port: int = 8781, directory: str | Path = ".") -> _FakeMockServer:
            started.append((port, str(directory)))
            return cls(port, str(directory))

        def stop(self) -> None:
            stopped.append(self.directory)

    monkeypatch.setattr("scripts.mock_server.MockServer", _FakeMockServer)
    config = _config(tmp_path, dataset_dir=dataset)
    engine = E2ERunner(
        config,
        product_runner=_fake_product_runner(),
        executor=_fake_executor(junit=True),
    )
    report = engine.run(persist=True)
    assert all(story.e2e_status == "ok" for story in report.stories)
    dirs = engine._story_mock_dirs
    assert started == [
        (8781, dirs["eval-021"]),
        (8781, dirs["eval-023"]),
    ]
    assert stopped == [dirs["eval-021"], dirs["eval-023"]]
    assert engine._mock_server is None
    assert engine._mock_serving_dir is None


def test_e2e_real_local_mock_server_serves_each_story_and_scores_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = tmp_path / "repo"
    for name, body in (("a", "MOCK A HOME"), ("b", "MOCK B HOME")):
        directory = repo_root / "mock_sites" / name
        directory.mkdir(parents=True)
        (directory / "index.html").write_text(f"<html><body>{body}</body></html>", encoding="utf-8")
    monkeypatch.setattr(eval_e2e, "_PROJECT_ROOT", repo_root)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    dataset = _write_dataset(
        tmp_path,
        {
            "eval-021": {
                **_golden(),
                "id": "eval-021",
                "site": "mock_a",
                "base_url": f"http://localhost:{port}/index.html",
                "mock_dir": "mock_sites/a",
            },
            "eval-022": {
                **_golden(),
                "id": "eval-022",
                "site": "mock_b",
                "base_url": f"http://localhost:{port}/index.html",
                "mock_dir": "mock_sites/b",
            },
        },
    )
    observed: list[tuple[str, str]] = []

    def product(golden: dict[str, Any], cfg: E2EConfig, session: Any) -> None:
        story_id = str(golden["id"])
        with urllib.request.urlopen(str(golden["base_url"]), timeout=5) as response:
            observed.append((story_id, response.read().decode("utf-8")))
        _, test_file = _write_package(story_id, _product_code())
        session.set("pipeline_conditions", _conditions())
        session.set("pipeline_saved_path", str(test_file))
        session.set("pipeline_results", _product_code())

    config = _config(tmp_path, dataset_dir=dataset, mock_port=port)
    engine = E2ERunner(config, product_runner=product, executor=_fake_executor(junit=True))
    report = engine.run(persist=True)
    assert [story_id for story_id, _ in observed] == ["eval-021", "eval-022"]
    assert "MOCK A HOME" in observed[0][1]
    assert "MOCK B HOME" in observed[1][1]
    for story in report.stories:
        assert story.e2e_status == "ok"
        assert story.tests_executed == 2
        assert story.tests_passed == 2
        assert story.tests_skipped == 0
        assert sum(item.matched for item in story.resolutions) == len(story.resolutions) == 2
    assert engine._mock_server is None
    with socket.socket() as sock:
        sock.settimeout(0.5)
        assert sock.connect_ex(("127.0.0.1", port)) != 0
