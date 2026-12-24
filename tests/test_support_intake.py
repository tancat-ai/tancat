"""Launch support intake: one support page, issue forms and links stay truthful.

The support page must tell a tester to run `tancat doctor` first, what evidence to
send, what not to send, and who gets a reply. The GitHub issue forms are the public
bug/news path; blank issues stay disabled and security goes private.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
SUPPORT = ROOT / "docs" / "user" / "guides" / "support.md"
DOCS_INDEX = ROOT / "docs" / "user" / "index.md"
MKDOCS = ROOT / "mkdocs.yml"
LANDING = ROOT / "landing"
TEMPLATES = ROOT / ".github" / "ISSUE_TEMPLATE"
SUPPORT_URL = "https://tancat.dev/docs/guides/support/"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(_text(path))


def test_the_support_page_is_linked_from_the_docs_home_and_nav() -> None:
    assert SUPPORT.exists(), "docs/user/guides/support.md is missing"
    assert "guides/support.md" in _text(MKDOCS), "mkdocs nav has no support page"
    assert "guides/support.md" in _text(DOCS_INDEX), "docs home has no support link"


def test_the_support_page_covers_the_required_guidance() -> None:
    text = _text(SUPPORT)
    assert text.isascii(), "support.md must stay ASCII"
    lowered = " ".join(text.split()).lower()

    for phrase in (
        "tancat doctor",
        "tancat --version",
        "operating system and install method",
        "story or criteria",
        "target url",
        "failing test name",
        "run id",
        "doctor` output",
        "redacted evidence sidecar",
        "two working days",
        "monday to friday",
        "uk business hours",
        "contractual service level",
        "terms of use",
        "security policy",
        "private vulnerability reporting",
        "model unreachable",
        "licence service cannot be reached during activation",
        "licence service cannot be reached during an update check",
        "installer stopped",
        "where run files are",
    ):
        assert phrase in lowered, f"support page does not say: {phrase!r}"

    assert "email support is a pro feature" in lowered
    assert "do not promise an email reply" in lowered
    assert "public github issues" in lowered
    assert "hello@tancat.dev" in text
    assert "stays on the free tier until you connect and retry" in lowered
    assert "upgrade goes ahead on the licence stored on this machine" in lowered
    assert "../reference/licensing.md#if-activation-fails" in text
    assert "../reference/licensing.md#when-the-licence-is-checked" in text
    assert "printed below it" in lowered
    assert "read the fix below any `fail` line" in lowered
    assert "beside" not in lowered
    assert "do not open a public issue" in lowered
    assert "status page" not in lowered, "support must not promise a status page"
    for forbidden in ("C:\\Users\\", "C:/Users/", "/Users/", "/home/"):
        assert forbidden not in text


def test_the_safety_line_is_plain_and_names_what_not_to_send() -> None:
    text = _text(SUPPORT)
    safety = "Please do not send your licence key, `licence.json`, `.env`, API keys, passwords or\ncustomer data."
    assert safety in text, "the short safety line is missing or changed materially"
    assert "never" not in safety.lower(), "the safety line should not use alarmist 'never' wording"


def test_the_support_page_relative_links_resolve() -> None:
    import re

    text = _text(SUPPORT)
    for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path_part = target.split("#", 1)[0]
        assert (SUPPORT.parent / path_part).resolve().exists(), f"broken support link: {target!r}"


def test_the_bug_report_form_asks_for_the_minimum_evidence() -> None:
    form = _yaml(TEMPLATES / "bug_report.yml")
    assert form["name"] == "Bug report"
    body = form["body"]
    by_id = {item.get("id"): item for item in body if item.get("id")}
    for required_id in ("version", "os-install", "what-happened", "expected", "steps"):
        item = by_id[required_id]
        assert item["validations"]["required"] is True, f"{required_id} must be required"
    for optional_id in ("doctor", "run-id", "screenshot"):
        item = by_id[optional_id]
        assert item["validations"]["required"] is False, f"{optional_id} must be optional"

    assert "tancat --version" in by_id["version"]["attributes"]["description"].lower()
    assert "tancat doctor" in by_id["doctor"]["attributes"]["label"].lower()
    assert "screenshot only after removing" in by_id["screenshot"]["attributes"]["description"].lower()
    safety = by_id["safety"]
    assert safety["type"] == "checkboxes"
    assert all(option["required"] is True for option in safety["attributes"]["options"])
    labels = " ".join(option["label"].lower() for option in safety["attributes"]["options"])
    assert "licence keys" in labels and "public" in labels
    markdown = " ".join(
        " ".join(item["attributes"]["value"] for item in body if item["type"] == "markdown").split()
    ).lower()
    assert "do not paste" in markdown
    assert "public" in markdown
    assert "pro account or licensing help" in markdown
    assert "free tier uses the docs and public github issues" in markdown


def test_the_feature_request_form_and_config_are_valid() -> None:
    form = _yaml(TEMPLATES / "feature_request.yml")
    assert form["name"] == "Feature request"
    by_id = {item.get("id"): item for item in form["body"] if item.get("id")}
    assert by_id["problem"]["validations"]["required"] is True
    assert by_id["solution"]["validations"]["required"] is True
    assert by_id["safety"]["type"] == "checkboxes"
    assert all(option["required"] is True for option in by_id["safety"]["attributes"]["options"])
    markdown = " ".join(
        " ".join(item["attributes"]["value"] for item in form["body"] if item["type"] == "markdown").split()
    ).lower()
    assert "pro account or licensing help" in markdown
    assert "free tier uses the docs and public github issues" in markdown

    config = _yaml(TEMPLATES / "config.yml")
    assert config["blank_issues_enabled"] is False
    links = config["contact_links"]
    urls = {link["url"] for link in links}
    assert "https://tancat.dev/docs/" in urls
    assert "mailto:hello@tancat.dev" in urls
    assert any("security" in url.lower() for url in urls)
    assert all(link["name"].strip() and link["about"].strip() for link in links)


def test_landing_and_docs_index_link_the_support_page() -> None:
    for page in ("index.html", "pricing.html", "trust.html", "install.html"):
        assert SUPPORT_URL in _text(LANDING / page), f"landing/{page} has no support link"
    assert "guides/support.md" in _text(DOCS_INDEX)
