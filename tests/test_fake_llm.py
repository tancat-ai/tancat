"""Routing tests for the canned responses in ``scripts/fake_llm.py``.

The full Action self-test workflow passes its story as a YAML block scalar, so
the fake LLM must recognise the ecommerce story even when a newline falls inside
the phrase ``add them to my cart``. The regression test reads the exact story
from the workflow's Learn flows step.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import yaml

from scripts.fake_llm import ECOMMERCE_CONDITIONS, FakeLLMServer

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "action-self-test-full.yml"
TARGET_URL = "http://127.0.0.1:8781/index.html"
QA_SYSTEM = "You are a QA Test Analyst."
CODER_SYSTEM = "You are a Playwright Python test engineer."


def _learn_flows_story() -> str:
    """Return the exact ``story`` input of the workflow's Learn flows step."""
    workflow: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = workflow["jobs"]["action-self-test-full"]["steps"]
    for step in steps:
        if step.get("name") == "Learn flows (self-test)":
            story = step["with"]["story"]
            assert isinstance(story, str)
            return story
    raise AssertionError("Learn flows (self-test) step not found in action-self-test-full.yml")


def _complete(fake: FakeLLMServer, system: str, user: str) -> str:
    response = httpx.post(
        f"{fake.url}/v1/chat/completions",
        json={
            "model": "fake-model",
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        },
        timeout=5.0,
    )
    response.raise_for_status()
    content = response.json()["choices"][0]["message"]["content"]
    assert isinstance(content, str)
    return content


def test_line_wrapped_action_story_returns_ecommerce_skeleton() -> None:
    """The workflow's multiline ecommerce story must serve the ecommerce canned replies."""
    story = _learn_flows_story()
    assert "add them to\nmy cart" in story, f"workflow story is no longer the line-wrapped regression case: {story!r}"

    with FakeLLMServer() as fake:
        conditions_reply = _complete(
            fake,
            QA_SYSTEM,
            f"User story:\n{story}\nKnown URLs:\n- {TARGET_URL}",
        )
        conditions = json.loads(conditions_reply)
        assert [row["id"] for row in conditions] == [row["id"] for row in ECOMMERCE_CONDITIONS], conditions

        skeleton = _complete(
            fake,
            CODER_SYSTEM,
            f"User story:\n{story}\nKnown URLs:\n- {TARGET_URL}\nGenerate pytest test functions. One per criterion.",
        )
        assert "def test_04_go_to_cart_page(" in skeleton
        assert 'condition_ref="TC-08"' in skeleton
        assert skeleton.count("@pytest.mark.evidence") == 8, skeleton

        fragment = _complete(
            fake,
            CODER_SYSTEM,
            f"User story:\n{story}\nKnown URLs:\n- {TARGET_URL}\n"
            "Generate EXACTLY ONE pytest test function for this condition.\n"
            "ID: TC-04\nText: Click the Cart link in the header navigation to go to the cart page",
        )
        assert "def test_04_go_to_cart_page(" in fragment, fragment


def test_non_ecommerce_story_still_returns_generic_skeleton() -> None:
    """Normalising the story must not turn the generic fallback story into ecommerce."""
    story = "As a visitor, I want to update my display name and see it saved afterwards."
    with FakeLLMServer() as fake:
        skeleton = _complete(
            fake,
            CODER_SYSTEM,
            f"User story:\n{story}\nKnown URLs:\n- {TARGET_URL}\nGenerate pytest test functions. One per criterion.",
        )
    assert "def test_01_home_page(" in skeleton
    assert "def test_04_go_to_cart_page(" not in skeleton
