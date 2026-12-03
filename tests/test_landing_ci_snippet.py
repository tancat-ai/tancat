"""t-1610: the CI snippet on the landing page asks for nothing.

The owner's objection: the block showed ``github-token: ${{ secrets.GITHUB_TOKEN }}``
under a label that said "paste this step", which reads as the site asking a visitor for
a credential. ``GITHUB_TOKEN`` is issued to the workflow run by GitHub itself and the
customer never handles it, so the landing page does not need it at all.

These tests hold three things:

1. no landing page carries a credential-shaped line: no ``secrets.``, no token input,
   no api-key input;
2. the snippet's label says what to do and names the workflow file it goes in;
3. every key the snippet passes is a real input of the action, so the copy cannot
   drift from ``action.yml`` in the other direction.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
LANDING = REPO_ROOT / "landing"
INDEX = LANDING / "index.html"
ACTION = REPO_ROOT / "action.yml"

#: Words that turn a code sample into a request for a credential, when they appear
#: as an input name or a value placeholder.
CREDENTIAL_MARKERS = ("secrets.", "github-token", "gitlab-token", "llm-api-key", "api_key")

#: The inputs the landing snippet shows. Keeping this list explicit means a new line
#: in the snippet has to be a deliberate edit here too.
SNIPPET_INPUTS = ("mode", "story", "url", "provider", "llm-base-url", "workspace")


def _ci_snippet() -> str:
    """The <pre> block inside the CI section of the landing page."""
    html = INDEX.read_text(encoding="utf-8")
    start = html.index('id="cli-ci"')
    end = html.index("</section>", start)
    section = html[start:end]
    match = re.search(r"<pre[^>]*><code>(.*?)</code></pre>", section, re.DOTALL)
    assert match is not None, "the CI section has no code block"
    return match.group(1)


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


def test_the_snippet_label_names_the_file_it_goes_in() -> None:
    """The label is an instruction with a destination, not the word "paste"."""
    html = INDEX.read_text(encoding="utf-8")
    start = html.index('id="cli-ci"')
    end = html.index("</section>", start)
    header = html[start:end].split("<pre", 1)[0]
    assert ".github/workflows/tests.yml" in header, "the snippet does not name the workflow file"
    assert "Add this step to your workflow" in header, "the snippet does not say what to do with it"
    assert "paste" not in header.lower(), "the label still says paste"


def test_the_snippet_passes_only_real_inputs() -> None:
    """Every key in the snippet exists in action.yml, and the set is the expected one."""
    declared = set(yaml.safe_load(ACTION.read_text(encoding="utf-8"))["inputs"])
    keys = re.findall(r"^\s{4}([a-z][a-z0-9-]*):", _ci_snippet(), re.MULTILINE)
    assert keys, "no inputs found in the snippet"
    assert [k for k in keys if k not in declared] == [], "the snippet passes an input the action has not"
    assert tuple(keys) == SNIPPET_INPUTS, (
        f"the landing snippet changed: {keys}. Edit SNIPPET_INPUTS with it, and keep credentials off the page."
    )
