"""The code validators run where generated code is finalized, not only in tests."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

import src.ui_pipeline as ui_pipeline
from src.file_utils import save_generated_test
from src.spec_analyzer import TestCondition

BAD_REGEX_CODE = (
    "import re\n"
    "from playwright.sync_api import Page\n\n"
    "def test_checkout(page: Page) -> None:\n"
    '    page.get_by_text(re.compile(r"(?i)cart"))\n'
)


def test_ui_pipeline_rejects_python_only_regex_before_any_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class FakeOrchestrator:
        last_result = None

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.last_result = None

        async def run_pipeline(self, **kwargs: Any) -> str:
            return BAD_REGEX_CODE

    monkeypatch.setattr(ui_pipeline, "LLMClient", lambda **kwargs: object())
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

    with pytest.raises(ValueError, match="Python-only regex syntax"):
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

    assert session.get("pipeline_saved_path") == ""
    assert session.get("pipeline_manifest_path") == ""
    assert list(tmp_path.iterdir()) == []


def test_save_generated_test_rejects_python_only_regex_before_writing(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Python-only regex syntax"):
        save_generated_test(BAD_REGEX_CODE, story_text="Checkout", output_dir=str(tmp_path))

    assert list(tmp_path.iterdir()) == []


def test_the_writer_and_ui_pipeline_share_the_same_validator_result() -> None:
    from src.code_validator import validate_generated_test_code

    error = validate_generated_test_code(BAD_REGEX_CODE)
    assert error is not None and "Python-only regex syntax" in error


def test_existing_generated_fixture_test_files_pass_the_wired_validators() -> None:
    from src.code_validator import validate_generated_test_code

    root = Path(__file__).resolve().parent.parent
    files = sorted(root.glob("fixtures/**/test_*.py"))
    assert files, "no generated fixture test files found"
    problems: list[str] = []
    for path in files:
        error = validate_generated_test_code(path.read_text(encoding="utf-8"))
        if error is not None:
            problems.append(f"{path.relative_to(root)}: {error}")
    assert problems == [], "\n".join(problems)
