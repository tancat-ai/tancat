"""t-2439: the landing pages do not advertise the deferred GitHub Action / CI integration.

The owner deferred the GitHub Action and CI pipeline integration from v1.0.0 (j-0602).
The old ``#cli-ci`` section carried an action snippet, a workflow label and a
GitLab / pull-request comment promise; all of it is removed. These tests hold the
removal without weakening the older t-1610 credential guard: no landing page may ask
for a credential.

Three rules:

1. no landing page shows an Action snippet, an Action reference, a workflow file
   or a link to docs/ci.md;
2. the old ``#cli-ci`` section and its workflow instructions are gone;
3. no landing page carries a credential-shaped line, as before.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LANDING = REPO_ROOT / "landing"
INDEX = LANDING / "index.html"

#: Markers that would advertise the deferred Action / CI integration as a feature.
FORBIDDEN_ACTION_MARKERS = (
    "uses: tancat-ai/tancat@",
    "tancat-ai/tancat@v1",
    "actions/checkout",
    'id="cli-ci"',
    "#cli-ci",
    "docs/ci.md",
    "GitHub Actions",
    ".github/workflows/tests.yml",
    "Add this step to your workflow",
)

#: Words that turn a code sample into a request for a credential (t-1610).
CREDENTIAL_MARKERS = ("secrets.", "github-token", "gitlab-token", "llm-api-key", "api_key")


def test_no_landing_page_advertises_the_deferred_action_or_ci_integration() -> None:
    """No landing page ships the deferred Action, a workflow snippet or docs/ci.md link."""
    offenders: list[str] = []
    for page in sorted(LANDING.glob("*.html")):
        text = page.read_text(encoding="utf-8")
        lowered = text.lower()
        for marker in FORBIDDEN_ACTION_MARKERS:
            if marker.lower() in lowered:
                offenders.append(f"{page.name}: {marker}")
    assert offenders == [], (
        "landing pages still advertise the deferred GitHub Action / CI integration:\n  " + "\n  ".join(offenders)
    )


def test_the_old_cli_ci_section_is_gone() -> None:
    """The #cli-ci section, its snippet and its workflow label are removed from the home page."""
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="cli-ci"' not in html, "the old #cli-ci section is still on the landing page"
    assert "uses: tancat-ai/tancat@" not in html, "the landing page still shows the Action snippet"
    assert ".github/workflows/tests.yml" not in html, "the landing page still names the workflow file"
    assert "Add this step to your workflow" not in html, "the workflow instruction still appears"
    assert "GitLab" not in html, "the landing page still promises GitLab CI support"


def test_no_landing_page_asks_for_a_credential() -> None:
    """No page in landing/ carries a ``secrets.`` expression or a token input line."""
    offenders: list[str] = []
    for page in sorted(LANDING.glob("*.html")):
        text = page.read_text(encoding="utf-8")
        for marker in CREDENTIAL_MARKERS:
            if marker in text:
                offenders.append(f"{page.name}: {marker}")
    assert offenders == [], (
        "a landing page carries credential-shaped copy; the visitor is not being asked for "
        "one, so it should not be shown one:\n  " + "\n  ".join(offenders)
    )
