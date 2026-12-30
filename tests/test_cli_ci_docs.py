"""t-2315: the user docs point browser buyers to the CLI and CI guide."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / "docs" / "user" / "guides" / "cli-and-ci.md"
MKDOCS = ROOT / "mkdocs.yml"
DOCS_INDEX = ROOT / "docs" / "user" / "index.md"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_cli_ci_guide_exists_in_nav_index_and_is_ascii() -> None:
    assert GUIDE.is_file(), "docs/user/guides/cli-and-ci.md is missing"
    text = _text(GUIDE)
    assert text.isascii(), "cli-and-ci.md must stay ASCII"
    assert "description:" in text.split("---", 2)[1], "guide has no front-matter description"
    assert "guides/cli-and-ci.md" in _text(MKDOCS), "mkdocs nav has no CLI and CI guide"
    assert "guides/cli-and-ci.md" in _text(DOCS_INDEX), "docs home has no CLI and CI guide link"
    nav = yaml.safe_load(_text(MKDOCS))["nav"]
    guides = next(section["Guides"] for section in nav if isinstance(section, dict) and "Guides" in section)
    assert any("cli-and-ci.md" in str(entry.get("CLI and CI", "")) for entry in guides if isinstance(entry, dict))


def test_cli_ci_guide_covers_the_commands_and_ci_setup() -> None:
    lowered = " ".join(_text(GUIDE).split()).lower()
    for phrase in (
        "the interactive cli",
        "python -m cli.main",
        "tancat run",
        "tancat run-tests",
        "tancat doctor",
        "tancat check-llm",
        "tancat licence",
        "tancat licence activate",
        "tancat licence status",
        "tancat licence release",
        "tancat_licence_file",
        "tancat-ai/tancat@v1",
        "docs/ci.md",
        "github actions",
        "gitlab",
        "pull request",
        "which interface to use",
    ):
        assert phrase in lowered, f"CLI and CI guide does not cover: {phrase!r}"


def test_cli_ci_guide_is_linked_from_the_related_user_pages() -> None:
    for relative in (
        "docs/user/getting-started/install.md",
        "docs/user/getting-started/first-run.md",
        "docs/user/reference/licensing.md",
        "docs/user/guides/support.md",
        "docs/user/index.md",
    ):
        text = _text(ROOT / relative)
        assert "cli-and-ci.md" in text, f"{relative} does not link the CLI and CI guide"

    install = _text(ROOT / "docs/user/getting-started/install.md")
    assert "tancat" in install and "python -m cli.main" in install
    landing_install = _text(ROOT / "landing" / "install.html")
    assert "https://tancat.dev/docs/guides/cli-and-ci/" in landing_install
    assert "TANCAT_LICENCE_FILE" in landing_install


def test_cli_ci_guide_has_no_personal_home_paths() -> None:
    text = _text(GUIDE)
    for forbidden in ("C:\\Users\\", "C:/Users/", "/Users/", "/home/"):
        assert forbidden not in text, f"CLI and CI guide carries a personal path: {forbidden!r}"


def test_documented_action_mode_default_matches_action_yml_and_entrypoint() -> None:
    """The action's default mode must match what the docs say; drift broke this once."""
    import re

    action = yaml.safe_load(_text(ROOT / "action.yml"))
    action_default = action["inputs"]["mode"]["default"]
    assert action_default == "generate-only"

    entrypoint = _text(ROOT / "action" / "entrypoint.sh")
    fallback = re.search(r'MODE="\$\{MODE:-([a-z-]+)\}"', entrypoint)
    assert fallback is not None, "action/entrypoint.sh no longer declares the mode fallback"
    assert fallback.group(1) == action_default, "entrypoint mode fallback disagrees with action.yml"

    guide = _text(GUIDE)
    assert f"`{action_default}` (default)" in guide, "CLI and CI guide does not name the action default"
    assert "`generate-and-run` (default)" not in guide, "CLI and CI guide still calls generate-and-run the default"
    assert re.search(r"^\s+mode:\s*generate-and-run\s*$", guide, re.MULTILINE), (
        "the guide's GitHub Actions example must set mode: generate-and-run explicitly"
    )

    ci_doc = _text(ROOT / "docs" / "ci.md")
    table_defaults = re.findall(r"^\| `([a-z-]+)` \(default\) \|", ci_doc, re.MULTILINE)
    assert table_defaults == [action_default], f"docs/ci.md mode default disagrees with action.yml: {table_defaults}"
    assert "`generate-and-run` (default)" not in ci_doc, "docs/ci.md still calls generate-and-run the default"


def test_user_docs_use_plain_egress_and_label_copy() -> None:
    docs = ROOT / "docs" / "user"
    what_is = " ".join(_text(docs / "getting-started" / "what-is-tancat.md").split())
    assert "talks only to" not in what_is.lower()
    assert "our licence service when you activate a key or install an update" in what_is
    assert "pypi.org for the optional daily version check" in what_is
    config = _text(docs / "getting-started" / "configure-llm.md")
    support = _text(docs / "guides" / "support.md")
    assert "**Check My LLM**" in config and "**Check LLM**" not in config
    assert "**Check My LLM**" in support and "**Check LLM**" not in support
    licensing = _text(docs / "reference" / "licensing.md")
    assert "DRM" not in licensing and "RAG / flow-memory" not in licensing
    assert "A licence key tells TanCat what your plan allows." in licensing
    admin = _text(docs / "reference" / "administrator-setup.md")
    assert "Documents\\TanCat\\runs\\<run-id>\\package\\" in admin
    assert "Documents\\TanCat\\generated_tests\\" not in admin
    assert "not edited in Settings" in admin
