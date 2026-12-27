"""j-0570: generated-code validation and bounded recovery from the Riverstone smoke.

Two real failures from the local-Qwen smoke run are pinned here:
1. A generated test called a module fixture as an object (``mobile_context.new_page()``)
   without requesting it in its signature; the validator passed it and pytest failed
   with ``'FixtureFunctionDefinition' object has no attribute 'new_page'``.
2. An earlier run aborted at final validation with a stray ``]))`` closing-delimiter
   line (Line 117: unmatched ']'); recovery is bounded and never hides a failure by
   skipping or deleting a test.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

import pytest

from src.code_normalizer import repair_stray_closing_delimiters
from src.code_validator import (
    repair_missing_fixture_parameters,
    validate_generated_test_code,
    validate_python_syntax,
)
from src.test_generator import TestGenerator

MOBILE_FIXTURE_CODE = """\
import pytest
from playwright.sync_api import Page, expect

@pytest.fixture
def mobile_context(browser):
    context = browser.new_context(viewport={"width": 375, "height": 667})
    yield context
    context.close()

@pytest.mark.evidence(condition_ref="TC01.10", story_ref="S01")
def test_tc01_10_order_flow_mobile(page: Page, evidence_tracker):
    page = mobile_context.new_page()
    evidence_tracker.navigate("http://127.0.0.1:8800/index.html")
"""

FIXED_MOBILE_CODE = MOBILE_FIXTURE_CODE.replace(
    "def test_tc01_10_order_flow_mobile(page: Page, evidence_tracker):",
    "def test_tc01_10_order_flow_mobile(page: Page, evidence_tracker, mobile_context):",
)

BROKEN_SYNTAX = """\
from playwright.sync_api import Page, expect

def test_01_home(page: Page, evidence_tracker):
    evidence_tracker.navigate("https://example.com/")
    expect(page).to_have_url("https://example.com/"

def test_02_next(page: Page, evidence_tracker):
    evidence_tracker.click("a", label="next")
"""

GOOD_REPAIR = """\
from playwright.sync_api import Page, expect

def test_01_home(page: Page, evidence_tracker):
    evidence_tracker.navigate("https://example.com/")
    expect(page).to_have_url("https://example.com/")

def test_02_next(page: Page, evidence_tracker):
    evidence_tracker.click("a", label="next")
"""

BAD_SKIP_REPAIR = GOOD_REPAIR.replace(
    '    evidence_tracker.click("a", label="next")',
    '    pytest.skip("cannot verify")\n    evidence_tracker.click("a", label="next")',
)
BAD_SKIP_REPAIR = "import pytest\n" + BAD_SKIP_REPAIR

BAD_DELETE_REPAIR = """\
from playwright.sync_api import Page, expect

def test_01_home(page: Page, evidence_tracker):
    evidence_tracker.navigate("https://example.com/")
    expect(page).to_have_url("https://example.com/")
"""

BAD_DROP_STEP_REPAIR = GOOD_REPAIR.replace(
    '    evidence_tracker.click("a", label="next")',
    "    pass",
)


class _FakeRepairClient:
    def __init__(self, replies: list[str]) -> None:
        self.replies = list(replies)
        self.calls: list[str] = []

    async def generate(self, prompt: str, **kwargs: Any) -> str:
        self.calls.append(prompt)
        return self.replies.pop(0) if self.replies else ""


# ---------------------------------------------------------------------------
# 1. Missing fixture parameter: validator catches, safe repair adds it
# ---------------------------------------------------------------------------


def test_validator_catches_real_mobile_fixture_use_without_parameter() -> None:
    error = validate_generated_test_code(MOBILE_FIXTURE_CODE)
    assert error is not None
    assert "test_tc01_10_order_flow_mobile" in error
    assert "mobile_context" in error
    assert "without requesting it" in error


def test_repair_adds_missing_fixture_parameter_and_then_validates() -> None:
    repaired = repair_missing_fixture_parameters(MOBILE_FIXTURE_CODE)
    assert repaired == FIXED_MOBILE_CODE
    assert validate_python_syntax(repaired) is None
    assert validate_generated_test_code(repaired) is None


def test_writers_reject_the_unrepaired_mobile_fixture_code(tmp_path: Path) -> None:
    from src.file_utils import save_generated_test
    from src.orchestrator import PipelineRunResult
    from src.pipeline_writer import PipelineArtifactWriter

    with pytest.raises(ValueError, match="mobile_context"):
        save_generated_test(MOBILE_FIXTURE_CODE, story_text="Mobile order", output_dir=str(tmp_path))
    assert list(tmp_path.iterdir()) == []

    writer = PipelineArtifactWriter(output_dir=str(tmp_path))
    run_result = PipelineRunResult(final_code=MOBILE_FIXTURE_CODE)
    with pytest.raises(ValueError, match="mobile_context"):
        writer.write_run_artifacts(run_result=run_result, story_text="Mobile order")
    assert list(tmp_path.iterdir()) == []


def test_direct_fixture_call_is_not_repaired_and_stays_rejected() -> None:
    code = MOBILE_FIXTURE_CODE.replace("mobile_context.new_page()", "mobile_context()")
    assert repair_missing_fixture_parameters(code) == code
    error = validate_generated_test_code(code)
    assert error is not None and "mobile_context" in error


def test_validator_catches_missing_shared_fixture() -> None:
    code = "def test_01(page: Page):\n    evidence_tracker.navigate('https://example.com/')\n"
    error = validate_generated_test_code(code)
    assert error is not None
    assert "evidence_tracker" in error
    assert "without requesting it" in error


def test_plain_helper_call_is_valid_but_helper_object_use_is_caught() -> None:
    valid = "def _helper(page):\n    return page\n\ndef test_01(page):\n    _helper(page)\n"
    assert validate_generated_test_code(valid) is None

    broken = "def _helper(page):\n    return page\n\ndef test_01(page):\n    _helper.click()\n"
    error = validate_generated_test_code(broken)
    assert error is not None and "_helper" in error


# ---------------------------------------------------------------------------
# 2. Stray closing-delimiter line from the saved smoke failure
# ---------------------------------------------------------------------------


def test_repair_removes_stray_closing_line_only_when_file_then_parses() -> None:
    broken = """\
from playwright.sync_api import Page, expect

def test_01_home(page: Page, evidence_tracker):
    evidence_tracker.navigate("https://example.com/")
    expect(page).to_have_url("https://example.com/")
    ]))
"""
    assert validate_python_syntax(broken) is not None
    fixed, note = repair_stray_closing_delimiters(broken)
    assert "]))" not in fixed
    assert "line 6" in note and "]))" in note
    assert validate_python_syntax(fixed) is None
    assert "def test_01_home" in fixed


def test_repair_leaves_valid_multiline_calls_and_unrelated_syntax_errors_alone() -> None:
    valid_multiline = """\
def test_01(page):
    expect(
        page.locator(
            "x"
        )
    )
"""
    assert repair_stray_closing_delimiters(valid_multiline) == (valid_multiline, "")

    unrelated = "def test_01(page:\n    ]))\n"
    fixed, note = repair_stray_closing_delimiters(unrelated)
    assert fixed == unrelated
    assert note == ""


# ---------------------------------------------------------------------------
# Bounded model repair: keep tests/steps, never add skips
# ---------------------------------------------------------------------------


def test_model_repair_accepts_valid_candidate_and_is_bounded(tmp_path: Path) -> None:
    client = _FakeRepairClient([GOOD_REPAIR])
    generator = TestGenerator(client=cast(Any, client), output_dir=str(tmp_path), model_name="fake")
    repaired, note = asyncio.run(generator.repair_generated_code(BROKEN_SYNTAX, "unmatched '('", max_attempts=1))
    assert repaired == GOOD_REPAIR
    assert "attempt 1" in note
    assert len(client.calls) == 1
    assert validate_generated_test_code(repaired) is None


def test_model_repair_stops_at_max_attempts(tmp_path: Path) -> None:
    client = _FakeRepairClient(["def still_broken(", GOOD_REPAIR])
    generator = TestGenerator(client=cast(Any, client), output_dir=str(tmp_path), model_name="fake")
    repaired, note = asyncio.run(generator.repair_generated_code(BROKEN_SYNTAX, "error", max_attempts=1))
    assert repaired == ""
    assert "still invalid" in note
    assert len(client.calls) == 1

    client2 = _FakeRepairClient(["def still_broken(", GOOD_REPAIR])
    generator2 = TestGenerator(client=cast(Any, client2), output_dir=str(tmp_path), model_name="fake")
    repaired2, _note2 = asyncio.run(generator2.repair_generated_code(BROKEN_SYNTAX, "error", max_attempts=2))
    assert repaired2 == GOOD_REPAIR
    assert len(client2.calls) == 2


@pytest.mark.parametrize(
    ("candidate", "reason_part"),
    [
        (BAD_SKIP_REPAIR, "added a skip"),
        (BAD_DELETE_REPAIR, "changed the test functions"),
        (BAD_DROP_STEP_REPAIR, "removed evidence_tracker calls"),
    ],
)
def test_model_repair_rejects_skip_deleted_or_weakened_candidates(
    tmp_path: Path, candidate: str, reason_part: str
) -> None:
    client = _FakeRepairClient([candidate])
    generator = TestGenerator(client=cast(Any, client), output_dir=str(tmp_path), model_name="fake")
    repaired, note = asyncio.run(generator.repair_generated_code(BROKEN_SYNTAX, "error", max_attempts=1))
    assert repaired == ""
    assert reason_part in note


# ---------------------------------------------------------------------------
# ui_pipeline: recovery happens before validation; no package when still broken
# ---------------------------------------------------------------------------


def _run_ui_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    *,
    client: Any | None = None,
) -> tuple[Any, str | None]:
    import src.ui_pipeline as ui_pipeline
    from src.spec_analyzer import TestCondition

    class FakeOrchestrator:
        last_result = None

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.last_result = None

        async def run_pipeline(self, **kwargs: Any) -> str:
            return code

    fake_client = client if client is not None else object()
    monkeypatch.setattr(ui_pipeline, "LLMClient", lambda **kwargs: fake_client)
    monkeypatch.setattr(ui_pipeline, "TestOrchestrator", FakeOrchestrator)
    conditions = [
        TestCondition(
            id="TC-001",
            type="happy_path",
            text="Add to cart",
            expected="Item added to cart",
            source="test",
        )
    ]
    session = ui_pipeline.PipelineSessionState()
    error: str | None = None
    try:
        asyncio.run(
            ui_pipeline.run_pipeline(
                user_story="Add an item to the cart",
                criteria="1. Add to cart",
                provider="openai-local",
                provider_base_url="http://127.0.0.1:9999/v1",
                model_name="fake",
                target_urls=["http://localhost:9999/index.html"],
                consent_mode="auto-dismiss",
                reviewed_conditions=conditions,
                session=session,
            )
        )
    except Exception as exc:  # captured so the test can assert the honest failure
        error = str(exc)
    return session, error


def test_ui_pipeline_repairs_real_mobile_fixture_before_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    session, error = _run_ui_pipeline(monkeypatch, MOBILE_FIXTURE_CODE)
    assert error is None
    assert "def test_tc01_10_order_flow_mobile(page: Page, evidence_tracker, mobile_context):" in (
        session.get("pipeline_results") or ""
    )
    notes = session.get("pipeline_code_recovery") or []
    assert any("fixture parameter" in note for note in notes)


def test_ui_pipeline_repairs_stray_closing_line_before_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = GOOD_REPAIR + "\n    ]))\n"
    session, error = _run_ui_pipeline(monkeypatch, broken)
    assert error is None
    assert "]))" not in (session.get("pipeline_results") or "")
    notes = session.get("pipeline_code_recovery") or []
    assert any("stray closing-delimiter" in note for note in notes)


def test_ui_pipeline_uses_one_model_repair_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeRepairClient([GOOD_REPAIR])
    session, error = _run_ui_pipeline(monkeypatch, BROKEN_SYNTAX, client=client)
    assert error is None
    assert session.get("pipeline_results") == GOOD_REPAIR
    assert len(client.calls) == 1
    notes = session.get("pipeline_code_recovery") or []
    assert any("model repair attempt 1" in note for note in notes)


def test_ui_pipeline_never_writes_when_repair_cannot_fix(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeRepairClient([BAD_SKIP_REPAIR])
    session, error = _run_ui_pipeline(monkeypatch, BROKEN_SYNTAX, client=client)
    assert error is not None
    assert "Generated code failed syntax validation" in error
    assert "No test package was written" in error
    assert "added a skip" in (session.get("pipeline_code_recovery") or [""])[0]
    assert session.get("pipeline_saved_path") == ""
    assert session.get("pipeline_manifest_path") == ""
