"""UI row review: the count, the bulk action, and the generation gate."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest

from src.spec_analyzer import TestCondition
from src.test_plan import TestPlan
from src.test_table import TestRow, TestTable
from tests.apptest_support import APPTEST_TIMEOUT

APP_PATH = str(Path(__file__).resolve().parents[1] / "streamlit_app.py")


def _plan() -> TestPlan:
    return TestPlan.from_conditions(
        story_ref="story_x",
        sprint="Backlog",
        conditions=[
            TestCondition(
                id="TC01",
                type="happy_path",
                text="The login form accepts valid credentials",
                expected="Login succeeds",
                source="AC 1",
                src="manual",
            )
        ],
    )


def _table(*, confirmed: set[str], bulk: set[str] | None = None) -> TestTable:
    return TestTable(
        rows=[
            TestRow(id="T01", condition_ref="TC01", intent="Log in", row_index=1),
            TestRow(id="T02", condition_ref="TC01", intent="Reject bad password", row_index=2),
        ],
        confirmed_ids=confirmed,
        bulk_confirmed_ids=bulk or set(),
    )


def _app(table: TestTable) -> AppTest:
    mock_llm = MagicMock()
    mock_llm.generate.return_value = ""
    mock_llm.list_models.return_value = []
    mock_cls = MagicMock()
    mock_cls.return_value = mock_llm
    mock_cls.set_session_provider = MagicMock()

    with (
        patch("src.llm_client.LLMClient", new=mock_cls),
        patch.object(Path, "exists", lambda self: False),
    ):
        at = AppTest.from_file(APP_PATH)
        at.session_state["requirements_text"] = "As a user I want to log in"
        at.session_state["plan_confirmed"] = True
        at.session_state["test_plan"] = _plan()
        at.session_state["test_table"] = table
        at.run(timeout=APPTEST_TIMEOUT)
    return at


def _run_button(at: AppTest) -> Any:
    return next(button for button in at.button if button.label == "Run Intelligent Pipeline")


def test_unreviewed_table_disables_generation() -> None:
    at = _app(_table(confirmed=set()))

    assert not at.exception
    assert _run_button(at).disabled is True
    assert any("Confirm all remaining" in button.label for button in at.button)


def test_bulk_confirmed_table_enables_generation() -> None:
    at = _app(_table(confirmed={"T01", "T02"}, bulk={"T01", "T02"}))

    assert not at.exception
    assert _run_button(at).disabled is False


def test_individually_reviewed_table_enables_generation() -> None:
    at = _app(_table(confirmed={"T01", "T02"}))

    assert not at.exception
    assert _run_button(at).disabled is False


def test_confirm_all_remaining_records_bulk_and_unlocks() -> None:
    at = _app(_table(confirmed=set()))
    confirm = next(button for button in at.button if "Confirm all remaining" in button.label)

    confirm.click()
    at.run(timeout=APPTEST_TIMEOUT)

    table = at.session_state["test_table"]
    assert table.confirmed_row_ids == {"T01", "T02"}
    assert table.bulk_confirmed_row_ids == {"T01", "T02"}
    assert _run_button(at).disabled is False
    assert any("Confirm all remaining (0)" in button.label for button in at.button)
