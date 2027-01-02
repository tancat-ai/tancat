"""Guard the llms.txt files and the TanCat coding-agent skill.

The landing and docs are built by two separate steps: landing/ is staged from
landing/site.manifest.json and docs/user/ is built by MkDocs. The two llms.txt
copies must stay identical, and neither must promise the deferred Action or CI
pipeline integration.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LANDING_LLMS = ROOT / "landing" / "llms.txt"
DOCS_LLMS = ROOT / "docs" / "user" / "llms.txt"
MANIFEST = ROOT / "landing" / "site.manifest.json"
SKILL = ROOT / "skills" / "tancat" / "SKILL.md"
REFUSAL = "This command needs a Pro licence. Buy a licence at tancat.dev, then run 'tancat licence activate <KEY>'."


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_llms_txt_exists_at_both_urls_and_is_short_ascii() -> None:
    assert LANDING_LLMS.is_file(), "landing/llms.txt is missing"
    assert DOCS_LLMS.is_file(), "docs/user/llms.txt is missing"
    text = _text(LANDING_LLMS)
    assert text.isascii()
    assert 40 <= len(text.splitlines()) <= 80, len(text.splitlines())


def test_the_two_llms_txt_copies_are_identical() -> None:
    assert LANDING_LLMS.read_bytes() == DOCS_LLMS.read_bytes()


def test_landing_manifest_publishes_llms_txt() -> None:
    assert "llms.txt" in json.loads(_text(MANIFEST))["publish"]


def test_llms_txt_names_required_links_commands_and_skill() -> None:
    text = _text(LANDING_LLMS)
    for required in (
        "https://tancat.dev/install.html",
        "https://tancat.dev/docs/",
        "https://tancat.dev/docs/getting-started/install/",
        "https://tancat.dev/docs/getting-started/configure-llm/",
        "https://tancat.dev/docs/guides/cli-and-ci/",
        "https://tancat.dev/docs/reference/licensing/",
        "tancat run",
        "tancat run-tests",
        "tancat check-llm",
        "tancat licence status",
        "tancat doctor",
        "tancat update --check",
        "skills/tancat/SKILL.md",
    ):
        assert required in text, f"llms.txt does not mention {required!r}"
    assert "Free includes the browser UI" in text
    assert "Pro adds local headless" in text
    assert SKILL.is_file(), "skills/tancat/SKILL.md is missing"


def test_skill_names_the_exact_free_refusal_and_the_tools() -> None:
    text = _text(SKILL)
    assert text.startswith("---\nname: tancat\ndescription: Use when an AI coding agent needs to drive TanCat")
    assert REFUSAL in text
    for command in ("tancat doctor", "tancat check-llm", "tancat run", "tancat run-tests"):
        assert command in text


def test_llms_txt_and_skill_do_not_promise_ci_integration() -> None:
    for path in (LANDING_LLMS, SKILL):
        text = _text(path)
        assert "GitHub Action and CI pipeline integration are not part of v1.0.0." in text
        for forbidden in (
            "tancat-ai/tancat@v1",
            "actions/checkout",
            "GitLab CI template",
            "CI pipeline integration is available",
        ):
            assert forbidden not in text, f"{path} promises CI integration: {forbidden!r}"


def test_llms_txt_and_skill_have_no_local_paths() -> None:
    for path in (LANDING_LLMS, SKILL):
        text = _text(path)
        for forbidden in ("C:\\Users\\", "C:/Users/", "/Users/", "/home/"):
            assert forbidden not in text, f"{path} has a local path: {forbidden!r}"
