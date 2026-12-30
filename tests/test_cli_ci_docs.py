"""t-2439: the user docs cover the CLI and local headless runs, not the deferred Action."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / "docs" / "user" / "guides" / "cli-and-ci.md"
MKDOCS = ROOT / "mkdocs.yml"
DOCS_INDEX = ROOT / "docs" / "user" / "index.md"
LANDING = ROOT / "landing"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_cli_headless_guide_exists_in_nav_index_and_is_ascii() -> None:
    assert GUIDE.is_file(), "docs/user/guides/cli-and-ci.md is missing"
    text = _text(GUIDE)
    assert text.isascii(), "cli-and-ci.md must stay ASCII"
    assert "description:" in text.split("---", 2)[1], "guide has no front-matter description"
    assert "# CLI and headless" in text, "guide title was not renamed to CLI and headless"
    assert "guides/cli-and-ci.md" in _text(MKDOCS), "mkdocs nav has no CLI and headless guide"
    assert "guides/cli-and-ci.md" in _text(DOCS_INDEX), "docs home has no CLI and headless guide link"
    nav = yaml.safe_load(_text(MKDOCS))["nav"]
    guides = next(section["Guides"] for section in nav if isinstance(section, dict) and "Guides" in section)
    assert any("cli-and-ci.md" in str(entry.get("CLI and headless", "")) for entry in guides if isinstance(entry, dict))
    index = _text(DOCS_INDEX)
    assert "[CLI and headless](guides/cli-and-ci.md)" in index


def test_cli_headless_guide_covers_commands_and_local_licence_setup() -> None:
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
        "local headless",
        "require a valid pro licence",
        "which interface to use",
        "not part of v1.0.0",
    ):
        assert phrase in lowered, f"CLI and headless guide does not cover: {phrase!r}"


def test_cli_headless_guide_does_not_advertise_the_deferred_action_or_ci_setup() -> None:
    lowered = " ".join(_text(GUIDE).split()).lower()
    for forbidden in (
        "tancat-ai/tancat@v1",
        "actions/checkout",
        "docs/ci.md",
        "github-token",
        "gitlab",
        "pull request",
        "## github actions",
        "## ci setup",
        "add this step to your workflow",
    ):
        assert forbidden not in lowered, f"CLI and headless guide still advertises: {forbidden!r}"


def test_cli_headless_guide_is_linked_from_the_related_user_pages() -> None:
    for relative in (
        "docs/user/getting-started/install.md",
        "docs/user/getting-started/first-run.md",
        "docs/user/reference/licensing.md",
        "docs/user/guides/support.md",
        "docs/user/index.md",
    ):
        text = _text(ROOT / relative)
        assert "cli-and-ci.md" in text, f"{relative} does not link the CLI and headless guide"

    install = _text(ROOT / "docs/user/getting-started/install.md")
    assert "tancat" in install and "python -m cli.main" in install
    assert "[CLI and headless](../guides/cli-and-ci.md)" in install
    landing_install = _text(LANDING / "install.html")
    assert "https://tancat.dev/docs/guides/cli-and-ci/" in landing_install
    assert "TANCAT_LICENCE_FILE" in landing_install


def test_cli_headless_guide_has_no_personal_home_paths() -> None:
    text = _text(GUIDE)
    for forbidden in ("C:\\Users\\", "C:/Users/", "/Users/", "/home/"):
        assert forbidden not in text, f"CLI and headless guide carries a personal path: {forbidden!r}"


def test_documented_action_mode_default_matches_action_yml_and_entrypoint() -> None:
    """The development reference keeps the action default and entrypoint in step."""
    action = yaml.safe_load(_text(ROOT / "action.yml"))
    action_default = action["inputs"]["mode"]["default"]
    assert action_default == "generate-only"

    entrypoint = _text(ROOT / "action" / "entrypoint.sh")
    fallback = re.search(r'MODE="\$\{MODE:-([a-z-]+)\}"', entrypoint)
    assert fallback is not None, "action/entrypoint.sh no longer declares the mode fallback"
    assert fallback.group(1) == action_default, "entrypoint mode fallback disagrees with action.yml"

    ci_doc = _text(ROOT / "docs" / "ci.md")
    table_defaults = re.findall(r"^\| `([a-z-]+)` \(default\) \|", ci_doc, re.MULTILINE)
    assert table_defaults == [action_default], f"docs/ci.md mode default disagrees with action.yml: {table_defaults}"
    assert "`generate-and-run` (default)" not in ci_doc, "docs/ci.md still calls generate-and-run the default"


def test_docs_ci_reference_is_marked_deferred_not_shipped() -> None:
    ci_doc = _text(ROOT / "docs" / "ci.md")
    top = " ".join(line.lstrip("> ").strip() for line in ci_doc.splitlines()[:12])
    assert "**Status:** deferred" in top, "docs/ci.md does not mark the Action as deferred at the top"
    assert "not part of v1.0.0" in top, "docs/ci.md does not say the Action is not part of v1.0.0"
    assert "maintained reference for development only" in top
    assert "not a customer v1.0.0 feature" in top
    assert "**Status:** shipped" not in ci_doc, "docs/ci.md still claims the Action is shipped"
    assert "shipped-check:" not in ci_doc


def test_customer_docs_remove_action_advertising_and_link_to_docs_ci() -> None:
    for path in sorted((ROOT / "docs" / "user").rglob("*.md")):
        text = _text(path)
        lowered = text.lower()
        assert "tancat-ai/tancat@" not in lowered, f"{path.name} still advertises the Action"
        assert "docs/ci.md" not in lowered, f"{path.name} still links the deferred CI reference"
        assert "actions/checkout" not in lowered, f"{path.name} still shows an Action workflow"
        assert "github actions" not in lowered, f"{path.name} still advertises GitHub Actions"
        assert "## github actions" not in lowered, f"{path.name} still has an Action chapter"

    for page in sorted(LANDING.glob("*.html")):
        text = _text(page)
        lowered = text.lower()
        assert "tancat-ai/tancat@" not in lowered, f"{page.name} still advertises the Action"
        assert "docs/ci.md" not in lowered, f"{page.name} still links the deferred CI reference"
        assert 'id="cli-ci"' not in lowered, f"{page.name} still has the old CI section"


def test_user_docs_name_the_real_update_check_command() -> None:
    install = _text(ROOT / "docs" / "user" / "getting-started" / "install.md")
    licensing = _text(ROOT / "docs" / "user" / "reference" / "licensing.md")
    landing_install = _text(LANDING / "install.html")
    pdf_source = _text(ROOT / "docs" / "implementation" / "tancat-pro-install-and-licence.html")
    for name, text in (
        ("install.md", install),
        ("licensing.md", licensing),
        ("landing/install.html", landing_install),
        ("install PDF source", pdf_source),
    ):
        assert "tancat config set update_check off" in text, f"{name} does not name the update-check command"
        assert "settings turns it off" not in text, f"{name} still points at a Settings switch that does not exist"
        assert "settings turns off" not in text, f"{name} still points at a Settings switch that does not exist"


def test_public_install_docs_pin_python_314() -> None:
    for relative in (
        "docs/user/getting-started/install.md",
        "docs/user/guides/cli-and-ci.md",
        "docs/user/guides/support.md",
        "landing/install.html",
        "docs/implementation/tancat-pro-install-and-licence.html",
    ):
        text = _text(ROOT / relative)
        assert 'uv tool install --python 3.14 "tancat[pdf,ocr]"' in text, f"{relative} lost the Python 3.14 pin"
    install = _text(ROOT / "docs/user/getting-started/install.md")
    assert 'uv tool upgrade --python 3.14 "tancat[pdf,ocr]"' in install, (
        "install guide upgrade lost the Python 3.14 pin"
    )


def test_what_is_tancat_audit_link_is_site_relative_and_resolves() -> None:
    what_is = _text(ROOT / "docs" / "user" / "getting-started" / "what-is-tancat.md")
    assert "[egress audit](/trust.html#egress)" in what_is
    assert "https://github.com/tancat-ai/tancat/blob/main/docs/security/egress-audit.md" not in what_is
    assert 'id="egress"' in _text(LANDING / "trust.html"), "the landing trust page has no egress anchor"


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
