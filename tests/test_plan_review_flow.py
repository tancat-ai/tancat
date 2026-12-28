"""Focused tests for j-0577: plan review layout, Expected copy, sign-off and
expansion handoff, and the single post-generation completion box."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest

from src.spec_analyzer import SpecAnalyzer, TestCondition, expected_from_criterion, observable_expected
from src.test_plan import TestPlan
from src.test_table import TestRow, TestTable
from src.ui_pipeline import plan_column_order, plan_rows_from_plan
from src.ui_pipeline import test_table_column_order as table_column_order
from tests.apptest_support import APPTEST_TIMEOUT

APP_PATH = str(Path(__file__).resolve().parents[1] / "streamlit_app.py")


def _condition(
    condition_id: str = "TC01.01",
    *,
    text: str = "On the home page, click the Menu link in the header navigation.",
    expected: str = "",
    flagged: bool = False,
) -> TestCondition:
    return TestCondition(
        id=condition_id,
        type="happy_path",
        text=text,
        expected=expected,
        source="Acceptance Criteria 1",
        flagged=flagged,
        src="manual",
    )


def _plan(*conditions: TestCondition, confirmed: set[str] | None = None) -> TestPlan:
    plan = TestPlan.from_conditions(
        story_ref="story_x",
        sprint="Backlog",
        conditions=list(conditions) or [_condition()],
    )
    for condition_id in confirmed or set():
        plan = plan.confirm(condition_id)
    return plan


def _table(*, confirmed: set[str] | None = None) -> TestTable:
    return TestTable(
        rows=[
            TestRow(id="T01", condition_ref="TC01.01", intent="Open menu", expected_action="CLICK"),
            TestRow(id="T02", condition_ref="TC01.01", intent="Menu items visible", expected_action="ASSERT"),
        ],
        confirmed_ids=confirmed or set(),
    )


def _app(**state: Any) -> AppTest:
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
        for key, value in state.items():
            at.session_state[key] = value
        at.run(timeout=APPTEST_TIMEOUT)
    return at


def _column_order(at: AppTest, index: int = 0) -> list[str]:
    return list(at.data_editor[index].proto.column_order)


# ---------------------------------------------------------------------------
# 1. Plan table layout
# ---------------------------------------------------------------------------


def test_reviewed_tick_sits_right_after_id_with_flag_secondary() -> None:
    order = plan_column_order(show_resolved_target=False)

    assert order[0] == "id"
    assert order[1] == "reviewed"
    assert order.index("flagged") > order.index("text")
    assert order.index("type") > order.index("flagged")
    assert "resolved_target" not in order


def test_resolved_target_only_listed_when_meaningful() -> None:
    order = plan_column_order(show_resolved_target=True)
    assert order.index("resolved_target") > order.index("flagged")


def test_rendered_plan_editor_puts_reviewed_beside_id_and_hides_resolved_target() -> None:
    at = _app(test_plan=_plan())

    assert not at.exception
    order = _column_order(at)
    assert order[0] == "id"
    assert order[1] == "reviewed"
    assert "resolved_target" not in order
    captions = " ".join(str(c.value) for c in at.caption)
    assert "column after ID" in captions


def test_rendered_plan_editor_shows_resolved_target_after_generation() -> None:
    at = _app(
        test_plan=_plan(),
        pipeline_verification_verdicts=[{"test_name": "test_tc01_01", "status": "passed", "checked": "'#menu'"}],
    )

    assert not at.exception
    order = _column_order(at)
    assert "resolved_target" in order
    captions = " ".join(str(c.value) for c in at.caption)
    assert "Resolved target shows" in captions


# ---------------------------------------------------------------------------
# 2. Empty columns: test-table Basis hidden until it has a value
# ---------------------------------------------------------------------------


def test_test_table_basis_column_hidden_until_a_row_is_reviewed() -> None:
    assert "basis" not in table_column_order(show_basis=False)
    assert "basis" in table_column_order(show_basis=True)


def test_rendered_test_table_hides_basis_before_review() -> None:
    at = _app(
        test_plan=_plan(confirmed={"TC01.01"}).sign_off(tester_name="Lee"), plan_confirmed=True, test_table=_table()
    )

    assert not at.exception
    table_editor = at.data_editor[-1]
    assert "basis" not in list(table_editor.proto.column_order)


def test_rendered_test_table_shows_basis_after_review() -> None:
    at = _app(
        test_plan=_plan(confirmed={"TC01.01"}).sign_off(tester_name="Lee"),
        plan_confirmed=True,
        test_table=_table(confirmed={"T01"}),
    )

    assert not at.exception
    table_editor = at.data_editor[-1]
    assert "basis" in list(table_editor.proto.column_order)


# ---------------------------------------------------------------------------
# 3. Expected outcome is not a copy of the action
# ---------------------------------------------------------------------------


def test_expected_from_action_step_is_an_observable_outcome() -> None:
    text = "On the Riverstone Bakery home page, click the Menu link in the header navigation."

    outcome = expected_from_criterion(text)

    assert outcome == "The Menu page opens and its content is visible"
    assert outcome.casefold() != text.casefold()


def test_expected_from_button_click_does_not_invent_a_page_open() -> None:
    for text in (
        "Click the Order a loaf button on the menu page.",
        "On the menu page, click the Order a loaf button.",
    ):
        outcome = expected_from_criterion(text)
        assert outcome == "The Order a loaf button responds"
        assert "page opens" not in outcome.lower()


def test_expected_from_smoke_navigate_and_verify_uses_the_verify_clause() -> None:
    text = "Navigate to the Riverstone Bakery home page and verify the Menu link is present in the header navigation."

    assert expected_from_criterion(text) == "the Menu link is present in the header navigation"


def test_expected_from_navigate_to_page_does_not_duplicate_page_word() -> None:
    outcome = expected_from_criterion("Navigate to the cart page.")

    assert outcome == "The cart page opens and its content is visible"
    assert "page page" not in outcome.lower()


def test_expected_from_hover_strips_the_preposition() -> None:
    outcome = expected_from_criterion("Hover over the product card.")

    assert outcome == "The product card responds to hover"
    assert not outcome.lower().startswith("the over")


def test_expected_from_multi_action_keeps_original_instead_of_garbage() -> None:
    text = "Select a size and click Add to cart."

    assert expected_from_criterion(text) == text.rstrip(".")


def test_derived_outcomes_never_emit_broken_shapes() -> None:
    shapes = [
        "Navigate to the Riverstone Bakery home page and verify the Menu link is present in the header navigation.",
        "Click the Order a loaf button on the menu page.",
        "Navigate to the cart page.",
        "Hover over the product card.",
        "Select a size and click Add to cart.",
        "On the Riverstone Bakery home page, click the Menu link in the header navigation.",
        "Verify the order confirmation message is shown.",
        "Select the Size option from the drop-down.",
        "Enter valid credentials in the username field.",
        "Expand the Filters section.",
        "Go to checkout.",
        "Submit the form.",
        "Log in with valid credentials.",
        "Check the cart page and click checkout.",
        "Click the logo.",
        "Type hello in the search box.",
        "Navigate to https://example.com/login.",
    ]

    for text in shapes:
        outcome = expected_from_criterion(text).casefold()
        if outcome == text.rstrip(".").casefold():
            # Unreliable shapes keep the original criterion rather than emit garbage.
            continue
        assert "page page" not in outcome, text
        assert " over the " not in outcome, text
        assert " and click " not in outcome, text
        assert "details appear" not in outcome, text


def test_expected_from_normal_happy_path_actions() -> None:
    assert expected_from_criterion("Select the Size option from the drop-down.") == (
        "The Size option is selected and its value is shown"
    )
    assert expected_from_criterion("Enter valid credentials in the username field.") == (
        "The username field accepts the input and shows the entered value"
    )
    assert expected_from_criterion("Expand the Filters section.") == (
        "The Filters section opens and its content is visible"
    )
    assert expected_from_criterion("Collapse the Filters section.") == "The Filters section closes"
    assert expected_from_criterion("Open the settings menu.") == ("The settings menu opens and its content is visible")
    assert expected_from_criterion("Go to checkout.") == "The checkout page opens and its content is visible"
    assert expected_from_criterion("Submit the form.") == "The form is submitted"
    assert expected_from_criterion("Log in with valid credentials.") == (
        "The user is signed in and the account content is visible"
    )


def test_expected_from_verify_criterion_still_strips_the_verb() -> None:
    assert expected_from_criterion("Verify the order confirmation message is shown.") == (
        "the order confirmation message is shown"
    )
    assert expected_from_criterion("Verify that the order confirmation message is shown.") == (
        "the order confirmation message is shown"
    )
    assert expected_from_criterion("Check that the cart badge shows 2.") == "the cart badge shows 2"


def test_expected_from_explicit_expected_clause_is_kept() -> None:
    assert expected_from_criterion("Click checkout -> expected: the payment form appears") == (
        "the payment form appears"
    )


def test_observable_expected_replaces_copied_action_text() -> None:
    text = "On the Riverstone Bakery home page, click the Menu link in the header navigation."

    assert observable_expected(text, text) == "The Menu page opens and its content is visible"
    assert observable_expected(text, "A custom outcome") == "A custom outcome"


def test_observable_expected_preserves_a_distinct_literal_expected() -> None:
    text = "Click the Order a loaf button on the menu page."

    assert observable_expected(text, "The cart count becomes 1") == "The cart count becomes 1"
    assert observable_expected(text, text) == "The Order a loaf button responds"


def test_observable_expected_keeps_original_when_no_reliable_outcome() -> None:
    text = "Select a size and click Add to cart."

    assert observable_expected(text, text) == text.rstrip(".")


def test_plan_rows_display_derived_outcome_instead_of_duplicate() -> None:
    text = "On the home page, click the Menu link in the header navigation."
    plan = _plan(_condition(text=text, expected=text))

    rows = plan_rows_from_plan(plan)

    assert rows[0]["expected"] == "The Menu page opens and its content is visible"
    assert rows[0]["expected"] != rows[0]["text"]


def test_plan_rows_preserve_a_good_expected_that_differs_from_the_action() -> None:
    text = "Click the Order a loaf button on the menu page."
    plan = _plan(_condition(text=text, expected="The cart shows one loaf"))

    rows = plan_rows_from_plan(plan)

    assert rows[0]["expected"] == "The cart shows one loaf"


def test_llm_parser_does_not_keep_a_copied_expected() -> None:
    analyzer = SpecAnalyzer(llm_client=MagicMock())
    response = (
        '[{"id": "TC01.01", "type": "happy_path", '
        '"text": "On the home page, click the Menu link in the header navigation.", '
        '"expected": "On the home page, click the Menu link in the header navigation.", '
        '"source": "AC 1", "flagged": false, "src": "ai", "intent": "journey_step"}]'
    )

    conditions = analyzer._parse_response(response)

    assert conditions[0].expected == "The Menu page opens and its content is visible"


def test_spec_analyzer_prompt_forbids_copying_text_into_expected() -> None:
    prompt = SpecAnalyzer.SYSTEM_PROMPT

    assert "observable outcome" in prompt.lower()
    assert 'NEVER copy "text" into "expected"' in prompt
    assert "Menu page opens with items visible" in prompt


# ---------------------------------------------------------------------------
# 4. Sign-off advances to Expand Conditions into Test Rows
# ---------------------------------------------------------------------------


def test_sign_off_advances_user_to_expand_step() -> None:
    at = _app(test_plan=_plan(confirmed={"TC01.01"}), plan_confirmed=False)

    tester = next(box for box in at.text_input if box.label == "Tester Name")
    tester.set_value("Lee")
    sign_off = next(button for button in at.button if button.label == "Save And Sign Off Test Plan")
    sign_off.click()
    at.run(timeout=APPTEST_TIMEOUT)

    assert not at.exception
    assert at.session_state["plan_confirmed"] is True
    assert at.session_state["plan_signoff_advanced"] is True
    assert any("Next step: expand the conditions into test rows" in str(box.value) for box in at.info)
    expand = next(button for button in at.button if button.label == "Expand Conditions into Test Rows")
    assert expand.proto.type == "primary"
    assert not any("Test Table" in expander.label for expander in at.expander)


# ---------------------------------------------------------------------------
# 5. Expansion auto-opens the Test Table with a completion state
# ---------------------------------------------------------------------------


def test_expand_conditions_auto_opens_the_table_and_reports_completion() -> None:
    at = _app(test_plan=_plan(confirmed={"TC01.01"}), plan_confirmed=True, test_table=None)
    expand = next(button for button in at.button if button.label == "Expand Conditions into Test Rows")

    with patch("src.ui.streamlit_app.build_test_table", return_value=_table()):
        expand.click()
        at.run(timeout=APPTEST_TIMEOUT)

    assert not at.exception
    assert isinstance(at.session_state["test_table"], TestTable)
    assert any("Expanded 1 condition(s) into 2 test row(s)" in str(box.value) for box in at.success)
    assert len(at.data_editor) >= 1
    assert not any(
        isinstance(marker, str) and "Test Table" in marker
        for marker in [getattr(expander, "label", "") for expander in at.expander]
    )


def test_existing_table_shows_completion_state_without_manual_expand() -> None:
    at = _app(
        test_plan=_plan(confirmed={"TC01.01"}).sign_off(tester_name="Lee"),
        plan_confirmed=True,
        test_table=_table(),
    )

    assert not at.exception
    assert any("Expanded 1 condition(s) into 2 test row(s)" in str(box.value) for box in at.success)


# ---------------------------------------------------------------------------
# 6. One post-generation completion box
# ---------------------------------------------------------------------------


def test_post_generation_shows_one_completion_box_with_captured_caption() -> None:
    at = _app(
        test_plan=_plan(),
        plan_confirmed=False,
        pipeline_results={"ok": True},
        pipeline_journey_captured_count=8,
    )

    assert not at.exception
    suite_boxes = [str(box.value) for box in at.success if "Suite generated" in str(box.value)]
    captured_boxes = [str(box.value) for box in at.success if "Captured context" in str(box.value)]
    assert len(suite_boxes) == 1
    assert captured_boxes == []
    captions = " ".join(str(c.value) for c in at.caption)
    assert "Captured context from 8 pages" in captions
    run_buttons = [button for button in at.button if button.label == "Go to Run & Fix"]
    assert len(run_buttons) == 1
    assert run_buttons[0].proto.type == "primary"
