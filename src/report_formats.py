"""Which report formats each local surface writes, in one place (j-0286).

The owner's rule, 2026-11-05: parity of facts, not coverage. Wherever a format
is offered the facts must agree, and every difference must carry a reason that
is written down here - a surface that silently drops HTML or JSON leaves a run
with nothing to check, which is the hole this table exists to catch.

The CI surface is listed (j-0296): its report.py now ships JSON and HTML beside
the PR-comment markdown, so the parity rule holds there too.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

#: The saved setting every surface edits for the Jira project key.
JIRA_PROJECT_KEY_SETTING = "jira_project_key"
#: The default when the setting was never saved (menu, UI, headless agree).
DEFAULT_JIRA_PROJECT_KEY = "TEST"
#: Set to "0" to turn the Jira report off completely (t-1970). The CI action
#: exports it: CI writes no Jira markdown (SURFACE_FORMATS["ci_action"]).
JIRA_EXPORT_ENV = "AITEST_JIRA_EXPORT"


def normalise_jira_project_key(raw: str | None) -> str:
    """Upper-case, trim and cap at 10 chars; empty when nothing usable is left."""
    return str(raw or "").strip().upper()[:10]


def resolve_jira_project_key(explicit: str = "", *, saved: str | None = None) -> str:
    """One project-key rule for every surface (t-1970).

    Order: an explicit key (headless ``--jira-project-key``), then the saved
    setting ``jira_project_key`` (what the menu and the UI edit), then ``TEST``.
    """
    if saved is None:
        from src.settings_store import load_setting

        saved = str(load_setting(JIRA_PROJECT_KEY_SETTING, DEFAULT_JIRA_PROJECT_KEY) or "")
    for candidate in (explicit, saved):
        value = normalise_jira_project_key(candidate)
        if value:
            return value
    return DEFAULT_JIRA_PROJECT_KEY


def jira_export_enabled(env: Mapping[str, str] | None = None) -> bool:
    """False only when the Jira report is explicitly switched off (t-1970).

    ``AITEST_JIRA_EXPORT=0`` (also false/no/off) means: write no ``report_jira.md``
    and raise no refusal - CI's declared format list excludes Jira and uses the
    PR/MR comment plus the issue body instead.
    """
    source = env if env is not None else os.environ
    raw = str(source.get(JIRA_EXPORT_ENV, "1")).strip().lower()
    return raw not in ("0", "false", "no", "off")


#: Every report format the package can actually write, and its human label.
REPORT_FORMATS: dict[str, str] = {
    "markdown": "Markdown (local)",
    "json": "JSON",
    "html": "HTML",
    "jira": "Jira-ready Markdown",
    "csv": "CSV",
    "ndjson": "NDJSON",
    "junit": "JUnit XML",
}

#: Which formats each local surface writes. A surface may offer MORE than the
#: required pair; it may not offer fewer.
SURFACE_FORMATS: dict[str, tuple[str, ...]] = {
    # Streamlit: the report service (markdown, JSON, HTML, Jira) plus the three
    # evidence exports on the Evidence & Reports page.
    "streamlit": ("markdown", "json", "html", "jira", "csv", "ndjson", "junit"),
    # The interactive menu: the same set, from the same writers (j-0286).
    "cli_menu": ("markdown", "json", "html", "jira", "csv", "ndjson", "junit"),
    # 'tancat run': the report service only. No evidence index is built on this
    # path, so the three evidence exports are not written - a recorded
    # difference, and the reason is that a headless run writes files and a
    # summary, not a browsable evidence store.
    "headless": ("markdown", "json", "html", "jira"),
    # The evidence CLI exports the index only; it has no reports to make.
    "evidence_cli": ("csv", "ndjson", "junit"),
    # The CI action: report.md is the PR comment, report.json and report.html
    # are the artefacts (j-0296). j-0452 routes the CI run through
    # PipelineRunService and makes all three carry the same facts S as the
    # product (run id, totals incl skipped, per-test reason/criterion/verdict;
    # report.html is the package's own refreshed report when it matches the
    # run). No Jira markdown: nothing consumes it, CI already files an issue,
    # and the action exports AITEST_JIRA_EXPORT=0 (t-1970) so its inner
    # `tancat run` writes none into the package either; CI-only extras (PR
    # comment/repair text, issue body, never auto-fix) are recorded in
    # docs/parity.md.
    "ci_action": ("markdown", "json", "html"),
}

#: The pair a run cannot be checked without. Every local surface must carry it.
PARITY_REQUIRED: tuple[str, ...] = ("json", "html")

#: Surfaces the parity test holds to the rule above. The CI surface is out of
#: scope until its own job settles it, and its current gap is named here so it
#: cannot be forgotten.
OUT_OF_SCOPE_SURFACES: dict[str, str] = {}
