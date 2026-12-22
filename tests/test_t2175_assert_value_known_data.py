"""t-2175 (d-0374): an exact-value assertion carries only real data.

``assert_value`` / ``assert_count`` may assert a value that is data - from the
resolver, from a fill typed earlier in the same test, or a quoted literal in the
story. A requirement sentence is never a value, however it is worded, so the
check falls back to visibility instead of inventing one.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from src.code_postprocessor import is_data_value, replace_token_in_line
from src.pipeline_models import PlaceholderUse, TestJourney, TestStep
from src.placeholder_orchestrator import PlaceholderOrchestrator

URL = "http://localhost:8781/generated_tests/mock_form.html"


def _emit(
    assertion_type: str = "toHaveValue",
    *,
    criterion: str = "",
    expected_value: object | None = None,
    filled_values: tuple[str, ...] = (),
    description: str = "First Name field",
) -> str:
    token = "{{ASSERT:First Name field}}"
    return replace_token_in_line(
        f"    {token}",
        "ASSERT",
        token,
        "'#firstName'",
        set(),
        description=description,
        assertion_type=assertion_type,
        criterion=criterion,
        expected_value=expected_value,
        filled_values=filled_values,
    )


# ---------------------------------------------------------------------------
# The shape test
# ---------------------------------------------------------------------------


def test_requirement_sentences_are_not_data() -> None:
    for sentence in (
        "Fill in the first name field with a value",
        "the first name field should hold the entered value",
        "The user enters their first name",
    ):
        assert is_data_value(sentence) is False, sentence


def test_data_shapes_are_accepted() -> None:
    for value in (
        "9",
        "12345",
        "3",
        "$49.99",
        "1990-05-15",
        "john@example.com",
        "+1 (555) 010-9999",
        "SKU-1234",
        "'John'",
    ):
        assert is_data_value(value) is True, value


# ---------------------------------------------------------------------------
# assert_value
# ---------------------------------------------------------------------------


def test_paraphrase_of_the_criterion_is_not_a_value() -> None:
    emitted = _emit(
        criterion="the first name field should hold the entered value",
        expected_value="the first name field should hold the entered value",
    )
    assert "assert_value" not in emitted, emitted
    assert "assert_visible('#firstName'" in emitted, emitted
    assert "entered value" not in emitted, emitted


def test_exact_criterion_sentence_is_not_a_value() -> None:
    """The d-0373 case stays refused under the structural rule."""
    emitted = _emit(
        criterion="Fill in the first name field with a value",
        expected_value="Fill in the first name field with a value",
    )
    assert "assert_value" not in emitted, emitted
    assert "assert_visible('#firstName'" in emitted, emitted


def test_quoted_literal_in_the_story_becomes_the_value() -> None:
    emitted = _emit(criterion="the first name field should hold 'John'")
    assert "assert_value('#firstName', 'John'" in emitted, emitted


def test_value_filled_earlier_in_the_test_becomes_the_value() -> None:
    emitted = _emit(
        criterion="the first name field should hold the entered value",
        expected_value="the first name field should hold the entered value",
        filled_values=("John",),
    )
    assert "assert_value('#firstName', 'John'" in emitted, emitted


def test_numeric_expected_value_is_kept() -> None:
    emitted = _emit(expected_value="12345")
    assert "assert_value('#firstName', '12345'" in emitted, emitted


def test_assert_text_still_uses_the_criterion_wording() -> None:
    emitted = _emit("toHaveText", criterion="the heading shows 'Welcome back'")
    assert "assert_text('#firstName', 'Welcome back'" in emitted, emitted


# ---------------------------------------------------------------------------
# assert_count
# ---------------------------------------------------------------------------


def test_count_with_a_number_is_kept() -> None:
    emitted = _emit("toHaveCount", expected_value="3")
    assert "assert_count('#firstName', 3" in emitted, emitted


def test_count_without_a_number_falls_back_to_visible() -> None:
    emitted = _emit(
        "toHaveCount",
        criterion="the list shows several items",
        expected_value="several items",
    )
    assert "assert_count" not in emitted, emitted
    assert "assert_visible('#firstName'" in emitted, emitted


# ---------------------------------------------------------------------------
# The fill context is wired through the orchestrator
# ---------------------------------------------------------------------------


def _orchestrate(placeholders: list[tuple[str, str]], criterion: str) -> str:
    lines = ["def test_first_name(page) -> None:"]
    steps: list[TestStep] = []
    for i, (action, description) in enumerate(placeholders, start=2):
        token = "{{" + f"{action}:{description}" + "}}"
        raw_line = f"    {token}"
        lines.append(raw_line)
        steps.append(
            TestStep(
                line_number=i,
                raw_line=raw_line,
                placeholders=[
                    PlaceholderUse(
                        token=token, action=action, description=description, line_number=i, raw_line=raw_line
                    )
                ],
            )
        )
    journey = TestJourney(test_name="test_first_name", start_line=1, end_line=len(lines), steps=steps)
    elements: list[dict[str, Any]] = [
        {
            "selector": "#firstName",
            "text": "First Name",
            "tag": "input",
            "role": "textbox",
            "id": "firstName",
            "classes": "form-control",
            "is_visible": True,
            "in_modal": False,
            "in_overlay": False,
            "heading": "First Name",
            "assertion_type": "toHaveValue",
        }
    ]
    orch = PlaceholderOrchestrator(starting_url=URL)
    return asyncio.run(
        orch._replace_placeholders_sequentially(
            skeleton_code="\n".join(lines),
            journeys=[journey],
            page_requirements=[],
            seed_urls=[URL],
            scraped_data={URL: elements},
            conditions=[SimpleNamespace(text=criterion, expected="")],
        )
    )


def test_the_fill_value_is_passed_from_the_orchestrator_to_the_value_check() -> None:
    code = _orchestrate(
        [("FILL", "First Name:John"), ("ASSERT", "First Name")],
        criterion="the first name field should hold the entered value",
    )
    assert "assert_value('#firstName', 'John'" in code, code


def test_the_orchestrator_does_not_turn_a_criterion_into_a_value() -> None:
    code = _orchestrate(
        [("ASSERT", "First Name")],
        criterion="the first name field should hold the entered value",
    )
    assert "assert_value" not in code, code
    assert "assert_visible('#firstName'" in code, code
