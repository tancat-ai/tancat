"""t-2243: verified keep-or-revert for self-heal, manual codegen and skip repair.

Real pytest child processes drive the gates (no mocked verification):
- a wrong auto patch is restored and never learned;
- a passing auto patch is kept and learned only after verification;
- a real hanging test is killed at the wall bound;
- manual codegen keeps+learns only on a pass, restores on failure;
- skip repair derives the step's action, refuses unknown/value actions, verifies.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from src import self_healing
from src.cli import pipeline_runner
from src.locator_repair import (
    CodegenOutcome,
    SkipRepairOutcome,
    apply_fix_from_codegen,
    apply_skip_repair,
)
from src.pytest_output_parser import RunResult, TestResult
from src.self_healing import HealingReport, SelfHealingRunner
from src.ui import ui_run_results
from tests.test_locator_repair_codegen import _FakeST, _install_fake_st, _Rerun


def _llm_response(old_line: str, new_line: str) -> str:
    return json.dumps(
        {
            "fixable": True,
            "diagnosis": "Wrong selector",
            "strategy": "replace_locator",
            "old_line": old_line,
            "new_line": new_line,
            "confidence": 0.9,
        }
    )


def _failed_sidecar(package: Path, test_name: str, locator: str, label: str = "Submit order") -> None:
    evidence = package / "evidence"
    evidence.mkdir(exist_ok=True)
    (evidence / f"{test_name}.evidence.json").write_text(
        json.dumps(
            {
                "test": {"name": test_name, "status": "failed"},
                "page": {"url": "https://shop.example.com/cart"},
                "steps": [
                    {
                        "type": "click",
                        "label": label,
                        "locator": locator,
                        "url": "https://shop.example.com/cart",
                        "result": {"status": "failed", "error": f"waiting for locator('{locator}')"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def test_auto_self_heal_reverts_wrong_patch_and_does_not_learn(tmp_path: Path) -> None:
    test_file = tmp_path / "test_keep_revert.py"
    original = "def test_selector():\n    raise TimeoutError(\"waiting for page.locator('#old')\")\n"
    test_file.write_text(original, encoding="utf-8")
    store = MagicMock()
    store.upsert_pattern.return_value = ("inserted", 1)
    mock_llm = MagicMock()
    mock_llm.generate_test.return_value = _llm_response(
        "raise TimeoutError(\"waiting for page.locator('#old')\")",
        "raise TimeoutError(\"waiting for page.locator('#wrong')\")",
    )

    runner = SelfHealingRunner(llm_client=mock_llm, max_iterations=1, rag_store=store)
    report = runner.heal(test_file)

    assert report.fixed == 0
    assert report.remaining == 1
    assert report.reverted == 1
    assert report.patches == []
    assert report.learned == 0
    assert test_file.read_text(encoding="utf-8") == original
    store.upsert_pattern.assert_not_called()

    receipt_path = tmp_path / "adaptation.json"
    assert receipt_path.is_file()
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["summary"]["applied"] == 0
    assert receipt["summary"]["reverted"] == 1
    assert receipt["bounds"]["wall_seconds"] == self_healing.VERIFY_TIMEOUT_S
    assert receipt["bounds"]["per_test_seconds"] == self_healing.VERIFY_TEST_TIMEOUT_S
    candidate = receipt["candidates"][0]
    assert candidate["status"] == "reverted"
    assert candidate["restored_matches_original"] is True
    assert candidate["restored_sha256"] == candidate["original_sha256"]
    assert report.receipt_path == str(receipt_path)


def test_auto_self_heal_keeps_passing_patch_and_learns_only_after_verification(tmp_path: Path) -> None:
    test_file = tmp_path / "test_keep_it.py"
    original = "def test_selector():\n    raise TimeoutError(\"waiting for page.locator('#old')\")\n"
    test_file.write_text(original, encoding="utf-8")
    _failed_sidecar(tmp_path, "test_selector", "#old")
    store = MagicMock()
    store.upsert_pattern.return_value = ("inserted", 1)
    mock_llm = MagicMock()
    mock_llm.generate_test.return_value = _llm_response(
        "raise TimeoutError(\"waiting for page.locator('#old')\")",
        'assert "#new-btn"  # page.locator("#new-btn").click()',
    )

    runner = SelfHealingRunner(llm_client=mock_llm, max_iterations=2, rag_store=store)
    report = runner.heal(test_file)

    assert report.fixed == 1
    assert report.remaining == 0
    assert report.reverted == 0
    assert report.learned == 1
    assert report.all_fixed is True
    assert "#new-btn" in test_file.read_text(encoding="utf-8")
    assert store.upsert_pattern.call_count == 1
    pattern = store.upsert_pattern.call_args.args[0]
    assert pattern.locator == "#new-btn"
    assert pattern.description == "Submit order"

    receipt = json.loads((tmp_path / "adaptation.json").read_text(encoding="utf-8"))
    assert receipt["summary"]["applied"] == 1
    assert receipt["summary"]["reverted"] == 0
    assert receipt["candidates"][0]["status"] == "applied"
    assert receipt["candidates"][0]["verification_status"] == "passed"


def test_self_heal_timeout_kills_a_real_hanging_pytest_and_child_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real subprocess timeout and process-tree kill, not a mocked RunResult."""
    monkeypatch.setattr(self_healing, "VERIFY_TIMEOUT_S", 3)
    monkeypatch.setattr(self_healing, "VERIFY_TEST_TIMEOUT_S", 60)
    tick = tmp_path / "child_tick.txt"
    test_file = tmp_path / "test_hang.py"
    test_file.write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "def test_hang():\n"
        f"    tick = Path({str(tick)!r})\n"
        "    subprocess.Popen([sys.executable, '-c',\n"
        "        'import sys, time, pathlib\\n'\n"
        "        'p = pathlib.Path(sys.argv[1])\\n'\n"
        "        'while True:\\n'\n"
        "        '    p.write_text(str(time.time()))\\n'\n"
        "        '    time.sleep(0.05)', str(tick)])\n"
        "    deadline = time.time() + 1.5\n"
        "    while not tick.exists() and time.time() < deadline:\n"
        "        time.sleep(0.05)\n"
        "    time.sleep(30)\n",
        encoding="utf-8",
    )

    started = time.monotonic()
    result = SelfHealingRunner._run_pytest(test_file)
    elapsed = time.monotonic() - started

    assert elapsed < 15, f"hanging pytest was not bounded: {elapsed:.1f}s"
    assert result.results == []
    assert "timed out" in result.raw_output.lower()
    assert tick.exists()
    first_tick = tick.read_text(encoding="utf-8")
    time.sleep(0.5)
    assert tick.read_text(encoding="utf-8") == first_tick, "a child process survived the wall-bound kill"


def _manual_test_source(expected_selector: str) -> str:
    return (
        "import pytest\n"
        "class Page:\n"
        "    def locator(self, selector):\n"
        f"        assert selector == {expected_selector!r}, f'got {{selector}}'\n"
        "        return self\n"
        "    def click(self):\n"
        "        return None\n"
        "@pytest.fixture\n"
        "def page():\n"
        "    return Page()\n"
        "def test_click(page):\n"
        "    page.locator('#old').click()\n"
    )


def test_auto_self_heal_reverts_patch_when_verification_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Leave enough wall time for the baseline failing pytest run to start; the
    # patched run sleeps 30s and must be killed at the 6s bound.
    monkeypatch.setattr(self_healing, "VERIFY_TIMEOUT_S", 6)
    monkeypatch.setattr(self_healing, "VERIFY_TEST_TIMEOUT_S", 60)
    test_file = tmp_path / "test_timeout_revert.py"
    original = "def test_selector():\n    raise TimeoutError(\"waiting for page.locator('#old')\")\n"
    test_file.write_text(original, encoding="utf-8")
    mock_llm = MagicMock()
    mock_llm.generate_test.return_value = _llm_response(
        "raise TimeoutError(\"waiting for page.locator('#old')\")",
        "import time; time.sleep(30)",
    )
    runner = SelfHealingRunner(llm_client=mock_llm, max_iterations=1, rag_store=MagicMock())

    started = time.monotonic()
    report = runner.heal(test_file)
    elapsed = time.monotonic() - started

    assert elapsed < 25
    assert report.fixed == 0
    assert report.remaining == 1
    assert report.reverted == 1
    assert report.run_error and "timeout" in report.run_error.lower()
    assert test_file.read_text(encoding="utf-8") == original
    receipt = json.loads((tmp_path / "adaptation.json").read_text(encoding="utf-8"))
    assert receipt["summary"]["applied"] == 0
    assert receipt["summary"]["reverted"] == 1
    assert receipt["summary"]["timed_out"] == 1
    assert receipt["candidates"][0]["status"] == "reverted"
    assert receipt["candidates"][0]["verification_status"] == "timed-out"


def test_manual_codegen_keeps_and_learns_only_after_the_test_passes(tmp_path: Path) -> None:
    test_file = tmp_path / "test_manual_ok.py"
    test_file.write_text(_manual_test_source("#right"), encoding="utf-8")
    store = MagicMock()
    store.upsert_pattern.return_value = ("inserted", 1)

    outcome = apply_fix_from_codegen(
        CodegenOutcome("captured", locator="#right"),
        original_locator="#old",
        line_number=13,
        test_file=test_file,
        step_label="Submit order",
        step_type="click",
        page_url="https://shop.example.com/cart",
        store=store,
        test_name="test_click",
    )

    assert outcome.applied is True
    assert outcome.verified is True
    assert outcome.reverted is False
    assert outcome.reason == ""
    assert "#right" in test_file.read_text(encoding="utf-8")
    store.upsert_pattern.assert_called_once()


def test_manual_codegen_reverts_wrong_selector_and_does_not_learn(tmp_path: Path) -> None:
    test_file = tmp_path / "test_manual_bad.py"
    original = _manual_test_source("#right")
    test_file.write_text(original, encoding="utf-8")
    store = MagicMock()

    outcome = apply_fix_from_codegen(
        CodegenOutcome("captured", locator="#wrong"),
        original_locator="#old",
        line_number=13,
        test_file=test_file,
        step_label="Submit order",
        step_type="click",
        page_url="https://shop.example.com/cart",
        store=store,
        test_name="test_click",
    )

    assert outcome.applied is False
    assert outcome.verified is False
    assert outcome.reverted is True
    assert outcome.reason
    assert test_file.read_text(encoding="utf-8") == original
    store.upsert_pattern.assert_not_called()
    assert outcome.learned.get("inserted") == 0
    assert "not learned" in outcome.learned.get("reason", "")


def _skip_test_source(expected_selector: str) -> str:
    return (
        "import pytest\n"
        "class Page:\n"
        "    def locator(self, selector):\n"
        f"        assert selector == {expected_selector!r}, f'got {{selector}}'\n"
        "        return self\n"
        "    def click(self):\n"
        "        return None\n"
        "@pytest.fixture\n"
        "def page():\n"
        "    return Page()\n"
        "def test_skip(page):\n"
        "    pytest.skip('no element')\n"
    )


def _skip_line(test_file: Path) -> int:
    lines = test_file.read_text(encoding="utf-8").splitlines()
    return next(i + 1 for i, line in enumerate(lines) if "pytest.skip" in line)


def test_skip_repair_derives_click_verifies_and_keeps(tmp_path: Path) -> None:
    test_file = tmp_path / "test_skip_ok.py"
    test_file.write_text(_skip_test_source("#cart"), encoding="utf-8")

    outcome = apply_skip_repair(
        test_file,
        line_number=_skip_line(test_file),
        locator="#cart",
        step_type="click",
        test_name="test_skip",
    )

    assert isinstance(outcome, SkipRepairOutcome)
    assert outcome.applied is True
    assert outcome.verified is True
    assert outcome.reverted is False
    assert "page.locator('#cart').click()" in test_file.read_text(encoding="utf-8")


def test_skip_repair_reverts_when_the_captured_selector_fails(tmp_path: Path) -> None:
    test_file = tmp_path / "test_skip_bad.py"
    original = _skip_test_source("#cart")
    test_file.write_text(original, encoding="utf-8")

    outcome = apply_skip_repair(
        test_file,
        line_number=_skip_line(test_file),
        locator="#wrong",
        step_type="click",
        test_name="test_skip",
    )

    assert outcome.applied is False
    assert outcome.reverted is True
    assert outcome.reason
    assert test_file.read_text(encoding="utf-8") == original


def test_skip_repair_refuses_unknown_or_value_actions_without_changing_the_file(tmp_path: Path) -> None:
    test_file = tmp_path / "test_skip_unknown.py"
    original = _skip_test_source("#cart")
    test_file.write_text(original, encoding="utf-8")

    unknown = apply_skip_repair(
        test_file,
        line_number=_skip_line(test_file),
        locator="#cart",
        step_type="",
        test_name="test_skip",
    )
    fill = apply_skip_repair(
        test_file,
        line_number=_skip_line(test_file),
        locator="#cart",
        step_type="fill",
        test_name="test_skip",
    )

    assert unknown.applied is False and unknown.reverted is False
    assert "cannot tell" in unknown.reason
    assert fill.applied is False and fill.reverted is False
    assert "needs its value" in fill.reason
    assert test_file.read_text(encoding="utf-8") == original


def test_ui_manual_codegen_failure_restores_file_and_says_why(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake_st = _FakeST()
    _install_fake_st(monkeypatch, fake_st)
    test_file = tmp_path / "test_manual_ui_bad.py"
    original = _manual_test_source("#right")
    test_file.write_text(original, encoding="utf-8")
    fake_st.session_state.update(
        {
            "repair_target": SimpleNamespace(
                failure_url="https://shop.example.com/cart", raw_locator="#old", line_number=13
            ),
            "repair_failure_url": "https://shop.example.com/cart",
            "repair_test_file": str(test_file),
            "repair_test_name": "test_click",
            "repair_step_label": "Submit order",
            "repair_step_type": "click",
        }
    )
    monkeypatch.setattr(
        ui_run_results,
        "run_codegen_session",
        lambda *args, **kwargs: CodegenOutcome("captured", locator="#wrong"),
    )

    with pytest.raises(_Rerun):
        ui_run_results._render_repair_browser_session()

    assert fake_st.session_state["repair_status"] == "error"
    message = fake_st.session_state["repair_message"]
    assert "Patch reverted" in message
    assert "original file was restored" in message
    assert test_file.read_text(encoding="utf-8") == original


def test_ui_self_heal_toast_is_honest_for_run_error_and_reverted_counts() -> None:
    failed_run = HealingReport(
        total_failures=0,
        fixed=0,
        remaining=0,
        run_error="verification produced no results (timeout)",
    )
    message, icon = ui_run_results._self_heal_toast(failed_run)
    assert "Self-heal did not complete" in message
    assert "timeout" in message
    assert icon == ":material/error:"
    assert "All tests already pass" not in message

    reverted = HealingReport(total_failures=1, fixed=0, remaining=1, reverted=1)
    message, icon = ui_run_results._self_heal_toast(reverted)
    assert "0/1" not in message
    assert "1 patch(es) reverted" in message
    assert "still failing" in message
    assert icon == ":material/warning:"

    partial = HealingReport(total_failures=2, fixed=1, remaining=1, reverted=1)
    message, _ = ui_run_results._self_heal_toast(partial)
    assert "Fixed 1/2" in message
    assert "1 reverted" in message
    assert "1 still failing" in message


def test_ui_self_heal_results_shows_run_error_and_reverted_metric(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_st = _FakeST()
    _install_fake_st(monkeypatch, fake_st)
    report = HealingReport(
        total_failures=0,
        fixed=0,
        remaining=0,
        reverted=1,
        run_error="verification produced no results (timeout)",
    )
    ui_run_results._render_self_healing_results(report)
    assert fake_st.metrics["Reverted"] == 1
    assert any(kind == "error" and "timeout" in msg for kind, msg in fake_st.messages)
    assert not any(kind == "success" for kind, _msg in fake_st.messages)


def test_ui_repair_result_panel_offers_revert_and_restores_original(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_st = _FakeST()
    _install_fake_st(monkeypatch, fake_st)
    test_file = tmp_path / "test_revert.py"
    original = "def test_x():\n    assert True\n"
    test_file.write_text(original, encoding="utf-8")
    fake_st.session_state.update(
        {
            "repair_status": "patched",
            "repair_message": "Locator patched and verified.",
            "repair_test_file": str(test_file),
            "repair_revert_file": str(test_file),
            "repair_revert_text": original,
            "pipeline_saved_path": str(test_file),
        }
    )
    test_file.write_text("def test_x():\n    assert False\n", encoding="utf-8")
    fake_st.clicked.add("Revert fix")

    with pytest.raises(_Rerun):
        ui_run_results._render_repair_result_panel()

    assert test_file.read_text(encoding="utf-8") == original
    assert fake_st.session_state["repair_status"] == "reverted"
    assert "reverted" in fake_st.session_state["repair_message"].lower()


def test_cli_self_heal_shows_run_error_and_reverted_counts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class _FakeRunner:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def heal(self, saved_path: str) -> HealingReport:
            return HealingReport(
                total_failures=1,
                fixed=0,
                remaining=1,
                reverted=1,
                iterations=1,
                run_error="test_a: verification produced no results (collection error)",
            )

    monkeypatch.setattr(self_healing, "SelfHealingRunner", _FakeRunner)
    monkeypatch.setattr(pipeline_runner, "render_nav", lambda *a, **k: None)
    monkeypatch.setattr(pipeline_runner, "nav_input", lambda *a, **k: "")
    session = type("Session", (), {})()
    session.pipeline_saved_path = "test_x.py"  # type: ignore[attr-defined]
    session.pipeline_run_result = RunResult(  # type: ignore[attr-defined]
        results=[TestResult("test_a", "failed", 1.0, "TimeoutError", "test_x.py")],
        total=1,
        failed=1,
    )

    pipeline_runner.self_heal_cli(session)

    out = capsys.readouterr().out
    assert "Run error" in out
    assert "verification produced no results" in out
    assert "Reverted       : 1" in out
    assert "0 fixed, 1 test(s) still failing, 1 patch(es) reverted." in out
    assert "All failures fixed" not in out
    assert "All tests pass" not in out
