"""Evidence viewer — hierarchical dashboard, search, single test view, heatmap & Gantt."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from src.evidence_export import export_evidence
from src.evidence_image import EMBED_PREVIEW_MAX_WIDTH
from src.evidence_index import EvidenceIndex
from src.gantt_utils import (
    build_durations_csv,
    build_gantt_chart,
    build_gantt_summary_sentences,
    load_gantt_entries,
)
from src.heatmap_utils import (
    build_confidence_heatmap,
    build_story_confidence,
    generate_suite_heatmap,
    list_evidence_urls,
    story_level_counts,
    story_level_label,
)
from src.report_builder import EVIDENCE_FONT_FAMILY
from src.report_utils import generate_annotated_journey, generate_annotated_screenshot
from src.storage import get_storage

#: Interactive evidence embeds run inside an iframe (st.iframe) so Streamlit's
#: st.html sanitizer cannot strip the SVG markers/scripts. The HTML is generated
#: from our own templates; every sidecar string is HTML/JSON escaped before it
#: reaches the page (report_builder.escape_html / json_for_script).
_OVERLAY_EMBED_HEIGHT = 900
_HEATMAP_EMBED_HEIGHT = 1000


def _embed_interactive_html(html: str, *, height: int, alt: str) -> None:
    """Render generated evidence HTML in a same-origin iframe that runs its script."""
    st.iframe(html, height=height, alt=alt)


def _base_test_name(name: str) -> str:
    """Return a test name without its pytest parameter suffix, e.g. ``[chromium]``."""
    import re

    return re.sub(r"\[.*\]$", "", name.strip())


_STATUS_WORDS: dict[str, str] = {
    "passed": "Passed",
    "failed": "Failed",
    "error": "Error",
    "skipped": "Skipped",
    "partial_pass": "Partial pass",
}


def _status_word(status: str) -> str:
    """Title-case a recorded status for display; keep unknown values readable."""
    value = str(status or "").strip()
    return _STATUS_WORDS.get(value.lower(), value.replace("_", " ").title())


def _format_run_id_date(run_id: str) -> str:
    """Show a run id or ISO timestamp as a readable date; keep an unknown id as it is.

    Run ids look like ``20261216-133759-generate``; legacy packages record an
    ISO-8601 timestamp instead. The old code passed ids to ``pd.to_datetime``,
    which raised DateParseError when a test actually had history rows (d-0351
    exposed it once the name matching was fixed).
    """
    import re

    raw = str(run_id or "").strip()
    match = re.match(r"^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})", raw)
    if match:
        year, month, day, hour, minute = match.groups()
        return f"{year}-{month}-{day} {hour}:{minute}"
    if "T" in raw:
        try:
            from datetime import datetime

            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return parsed.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return raw
    return raw


def _short_package_date(raw: str) -> str:
    """Readable date from a run id, ISO timestamp or package name; empty when unknown."""
    import re

    match = re.search(r"(\d{4})-?(\d{2})-?(\d{2})[T _-]?(\d{2}):?(\d{2})", str(raw or "").strip())
    if not match:
        return ""
    year, month, day, hour, minute = match.groups()
    try:
        from datetime import date

        month_abbr = date(int(year), int(month), 1).strftime("%b")
    except ValueError:
        return ""
    return f"{month_abbr} {int(day)}, {hour}:{minute}"


def _package_identity_for_run(run: Any) -> str:
    """The package key a recorded run belongs to, matching evidence ``test_package``.

    Run-layout packages are identified by their ``runs/<run-id>`` folder; legacy
    packages by their ``generated_tests/<package-name>`` folder. This is the same
    id the evidence index records, so "This package" scoping can compare them.
    """
    raw = str(getattr(run, "test_package", "") or "").strip()
    if raw:
        parts = Path(raw).parts
        if "runs" in parts:
            index = len(parts) - 1 - parts[::-1].index("runs")
            if index + 1 < len(parts):
                return parts[index + 1]
        if "generated_tests" in parts:
            index = len(parts) - 1 - parts[::-1].index("generated_tests")
            if index + 1 < len(parts):
                return parts[index + 1]
        name = Path(raw).name
        if name and name != "package":
            return name
    return str(getattr(run, "run_id", "") or raw)


def _run_package_cell(run: Any) -> str:
    """Package cell: the package name plus its run/date when one is recorded."""
    key = _package_identity_for_run(run)
    stamp = _short_package_date(str(getattr(run, "run_id", "") or "")) or _short_package_date(
        str(getattr(run, "created_at", "") or "")
    )
    return f"{key} ({stamp})" if stamp and stamp not in key else key


def _history_rows_for_test(test_name: str, runs: list[Any]) -> list[dict[str, Any]]:
    """Run-history rows for one test, matching with or without ``[chromium]``.

    d-0351: the evidence sidecar names the test ``test_x[chromium]`` but the
    run-results table stores ``test_x``; exact matching found nothing and
    every test claimed it had no history. Match on the parameter-free name.
    d-0376: each row also carries the package it came from, so runs of the same
    test name in different packages are not read as one test's clean history.
    """
    base_name = _base_test_name(test_name)
    rows: list[dict[str, Any]] = []
    for run in runs:
        package_key = _package_identity_for_run(run)
        package_cell = _run_package_cell(run)
        run_date = _format_run_id_date(str(getattr(run, "run_id", "") or ""))
        for test in run.results:
            if _base_test_name(test.name) == base_name:
                rows.append(
                    {
                        "Run Date": run_date,
                        "Package": package_cell,
                        "Package Key": package_key,
                        "Status": test.status,
                        "Duration (s)": test.duration,
                        "Error": test.error_message or "",
                    }
                )
    return rows


def _record_export(format_name: str, filename: str, content_hash: str = "") -> None:
    """Record one evidence export in the usage ledger (Phase 6e).

    Streamlit re-runs the whole script on every interaction, and the export
    strings are built eagerly just to populate the download buttons. Recording
    inside the exporter would therefore count every re-run. Recording on the
    button's ``on_click`` counts the actual download once - the event the
    monthly export cap is meant to measure. t-2152: identical content downloaded
    to the same filename counts once; new bytes are a new export. Best-effort: a
    metering failure must never break a download.
    """
    try:
        from src.usage_meter import UsageMeter

        UsageMeter().record_export(format_name, filename, content_hash=content_hash)
    except Exception:  # pragma: no cover - defensive
        pass


def _format_indexed_at(iso_string: str) -> str:
    """Format an ISO-8601 timestamp — always show date + time."""
    if not iso_string:
        return "–"
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(iso_string.replace("Z", "+00:00"))
        return dt.strftime("%b %d, %H:%M")
    except ValueError, TypeError:
        return iso_string[:16] if len(iso_string) >= 16 else iso_string


def _short_package_name(raw: str) -> str:
    """Turn a long auto-generated package dir name into something readable.

    e.g. ``test_20260720_132120_as_a_shopper…`` → ``Jul 20, 13:21``
    """
    import re

    m = re.search(r"(\d{4})(\d{2})(\d{2})[_-](\d{2})(\d{2})", raw)
    if m:
        y, mo, d, h, mi = m.groups()
        from datetime import date

        month_abbr = date(int(y), int(mo), 1).strftime("%b")
        return f"{month_abbr} {int(d)}, {h}:{mi}"
    return raw[:30] + ("…" if len(raw) > 30 else "")


def _evidence_dir_for_root(root: str | Path | None) -> Path | None:
    """Return the ``evidence/`` dir for a package root or test path, if present.

    Accepts a package directory, a test file inside one, or an evidence dir
    itself. Returns ``None`` when the path is empty or has no evidence yet.
    """
    if not root:
        return None
    path = Path(str(root))
    if path.is_file():
        path = path.parent
    if path.name == "evidence":
        return path if path.exists() else None
    candidate = path / "evidence"
    if candidate.exists():
        return candidate
    # Run layout (t-1951): runs/<run-id>/package has its sidecars in the
    # sibling runs/<run-id>/evidence directory.
    if path.name == "package":
        sibling = path.parent / "evidence"
        if sibling.exists():
            return sibling
    return None


def _pick_current_evidence_dir(
    evidence_dirs: list[Path],
    preferred_roots: list[str | Path | None],
) -> Path | None:
    """Return the evidence dir for the package the user is working on.

    Prefers the loaded/generated package (in order), then the most recently
    written evidence dir. Never falls back to the alphabetically-first
    (oldest) package, which is what ``evidence_dirs[0]`` used to give.
    """
    for root in preferred_roots:
        candidate = _evidence_dir_for_root(root)
        if candidate is not None:
            return candidate
    if not evidence_dirs:
        return None
    return max(evidence_dirs, key=lambda d: d.stat().st_mtime)


def render_export_downloads(
    index: EvidenceIndex,
    *,
    query: str = "",
    status: str | None = None,
    url_domain: str | None = None,
    condition_prefix: str | None = None,
) -> bool:
    """The three evidence download buttons, behind the same Free cap as the writers.

    j-0311/t-1485 and t-1488: an export is owned by ONE function. ``export_evidence``
    checks the cap, builds the bytes, and (here) defers the charge to the click;
    this panel only decides what to draw. When the cap is spent it shows the meter's
    own sentence instead of the buttons. Returns True when the buttons rendered.

    ``charge_meter=False`` is the UI's one difference: Streamlit re-runs the script on
    every interaction and the bytes are built eagerly just to fill the download
    widgets, so charging here would count every re-run. ``_record_export`` charges on
    the button's click - the moment the bytes actually leave.
    """
    from src.usage_meter import FreeTierLimitError

    def _text(format_name: str) -> str:
        """The bytes for one format, from the one export path (charge deferred)."""
        return export_evidence(
            index,
            format_name,
            query=query,
            status=status,
            url_domain=url_domain,
            condition_prefix=condition_prefix,
            charge_meter=False,  # charged on the click, not on every re-run
        )

    try:
        csv_data = _text("csv")
        ndjson_data = _text("ndjson")
        junit_data = _text("junit")
    except FreeTierLimitError as exc:
        st.warning(str(exc), icon=":material/warning:")
        return False

    st.markdown("**Export current results**")
    st.caption("Applies your current search and filters to the chosen format.")
    formats: dict[str, tuple[str, str, str, str]] = {
        "CSV (.csv)": ("csv", csv_data, "evidence_export.csv", "text/csv"),
        "NDJSON (.ndjson)": ("ndjson", ndjson_data, "evidence_export.ndjson", "application/x-ndjson"),
        "JUnit XML (.xml)": ("junit", junit_data, "evidence_junit.xml", "application/xml"),
    }
    col_format, col_download = st.columns([2, 1])
    with col_format:
        choice = st.selectbox(
            "Format",
            options=list(formats),
            key="evidence_export_format",
            help="Choose the file format, then download the results that match your filters.",
        )
    format_name, payload, file_name, mime = formats.get(choice, formats["CSV (.csv)"])
    payload_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    with col_download:
        st.download_button(
            "Download export",
            data=payload,
            file_name=file_name,
            mime=mime,
            width="stretch",
            on_click=_record_export,
            args=(format_name, file_name, payload_hash),
            icon=":material/download:",
        )
    return True


def coverage_ring(
    stories: list[Any],
    test_plan_state: dict[str, list[str]] | None,
) -> tuple[list[str], list[int], list[str], str]:
    """The dashboard ring's slices, each labelled by what it measures (t-1951).

    "Confirmed" alone read as "all tests passing". The slices are: Tester
    confirmed (signed off in the Living Test Plan), Has failures, Passed, not
    yet reviewed, and Skipped (not covered). When no test plan is loaded nothing
    can be confirmed, so that slice and its explanation are hidden instead of
    showing a zero slice and a paragraph of jargon (d-0334/d-0341).
    """
    counts = story_level_counts(stories)
    labels: list[str] = []
    values: list[int] = []
    colors: list[str] = []
    caption = ""
    if test_plan_state is not None:
        labels.append("Tester confirmed")
        values.append(counts["confirmed"])
        colors.append("#1D9E75")
        caption = "Tester confirmed = you signed this story off in the test plan."
    labels.extend(["Has failures", "Passed, not yet reviewed", "Skipped, not covered"])
    values.extend([counts["gaps"], counts["unreviewed"], counts["skipped"]])
    colors.extend(["#F09595", "#9FE1CB", "#6B7280"])
    if counts["pending"]:
        labels.append("Partially covered")
        values.append(counts["pending"])
        colors.append("#FAC775")
    return labels, values, colors, caption


def story_overview_explanation(stories: list[Any]) -> str:
    """Plain sentence explaining what the story coverage blocks show.

    The owner could see a green block with S01 and counts but not what it
    meant (j-0589). This says how many tests the story has, their result, and
    what the block colour and label mean.
    """
    if not stories:
        return ""
    if len(stories) > 1:
        test_total = sum(len(story.tests) for story in stories)
        word = "test" if test_total == 1 else "tests"
        return (
            f"This overview has {len(stories)} stories and {test_total} {word}. "
            "Each block is one story and shows the tests that passed, failed, or were skipped."
        )
    story = stories[0]
    ref = story.story_ref if story.story_ref != "unknown" else "This story"
    test_count = int(story.total_conditions_with_evidence or 0) or len(story.tests)
    if test_count == 0:
        return (
            f"Story {ref} has no recorded tests yet."
            if ref != "This story"
            else "This story has no recorded tests yet."
        )
    word = "test" if test_count == 1 else "tests"
    counts = f"{story.passed_conditions} passed, {story.failed_conditions} failed, {story.skipped_conditions} skipped"
    label = story_level_label(story.level)
    reasons = {
        "ai_covered_unreviewed": (
            "No test failed, but a tester has not reviewed it in the test plan yet, "
            'so its block is pale green and reads "Passed, not yet reviewed".'
        ),
        "gap_open_question": ('At least one test failed, so its block is pink and reads "Has Failures / Gaps".'),
        "skipped_not_covered": (
            'Only skipped tests were recorded, so its block is grey and reads "Skipped (Not Covered)".'
        ),
        "tester_confirmed": (
            'A tester confirmed it in the test plan, so its block is dark green and reads "Tester Confirmed".'
        ),
        "partial_pending": (
            'Some tests have results and some do not, so its block is amber and reads "Partially Covered".'
        ),
        "not_in_scope": "It is out of scope.",
    }
    reason = reasons.get(str(story.level), f'Its status is "{label}".')
    subject = f"Story {ref}" if ref != "This story" else "This story"
    return f"{subject} has {test_count} {word}: {counts}. {reason}"


class EvidenceViewer:
    """Renders the redesigned evidence viewer section."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir

    def render(self) -> None:
        from src.ui_pipeline import find_all_evidence_dirs, find_evidence_sidecars

        sidecars = find_evidence_sidecars(self.base_dir)
        evidence_dirs = find_all_evidence_dirs(self.base_dir)

        # t-1951: a fresh run keeps its evidence in runs/<run-id>/evidence; the
        # generated_tests dir can be empty or absent while the run exists.
        if not sidecars:
            st.info(
                "No test evidence yet. Run a suite from Run & Fix to record what each test saw.",
                icon=":material/info:",
            )
            return

        # Both tabs must follow the package the user is actually working on.
        # ``evidence_dirs[0]`` is the alphabetically-first (oldest) package, so
        # the heatmap and Gantt used to show stale data from an unrelated run.
        current_dir = _pick_current_evidence_dir(
            evidence_dirs,
            [
                st.session_state.get("loaded_package_root"),
                st.session_state.get("pipeline_saved_path"),
            ],
        )

        top_tabs = st.tabs(["Per-test results & overview", "Suite heatmap", "Coverage heatmap", "Test durations"])

        with top_tabs[0]:
            # t-1951: the per-test record (search, per-test detail) is the
            # reliable part, so it comes first; the overview charts sit below it.
            self._render_advanced_search(sidecars)
            st.divider()
            self._render_dashboard(current_dir)

        with top_tabs[1]:
            self._render_suite_heatmap(current_dir)

        with top_tabs[2]:
            self._render_coverage_heatmap(current_dir)

        with top_tabs[3]:
            self._render_gantt_timeline(current_dir)

    # ── Level 1: Dashboard ───────────────────────────────────────────────

    def _render_dashboard(self, current_evidence_dir: Path | None) -> None:
        from src.run_history_chart import build_run_history_chart
        from src.run_result_persistence import get_flaky_tests, load_all_executions

        st.subheader("Test pack overview", icon=":material/dashboard:")

        generated_tests_dir = get_storage().generated_tests_dir()
        # t-2150: dashboard totals/flaky markers count every execution.
        runs = load_all_executions(generated_tests_dir)
        if not runs:
            st.info(
                "No run history yet. Run a suite from Run & Fix to see it here.",
                icon=":material/info:",
            )
            return

        packages: list[str] = list({r.test_package for r in runs if r.test_package}) or ["All"]
        packages_sorted = sorted(packages)
        scope_options = ["All"] + packages_sorted if packages_sorted != ["All"] else ["All"]
        scope_labels = {p: _short_package_name(p) for p in scope_options}

        col_scope, col_metrics = st.columns([1, 3])
        with col_scope:
            scope = st.selectbox(
                "Test Pack",
                options=scope_options,
                format_func=lambda p: scope_labels.get(p, p),
                help="Filter the dashboard to a specific generated test package.",
                key="dashboard_scope",
            )

        filtered_runs = self._filter_runs_by_package(runs, scope)

        from src.run_history_chart import pass_rate_percent

        total_runs = len(filtered_runs)
        total_passed = sum(r.passed for r in filtered_runs)
        total_failed = sum(r.failed for r in filtered_runs)
        total_skipped = sum(r.skipped for r in filtered_runs)
        total_errors = sum(r.errors for r in filtered_runs)
        # t-1951: ONE pass-rate definition everywhere: passed / all tests
        # (skipped included), the same formula the trend chart and CLI use.
        avg_pass_rate = pass_rate_percent(total_passed, total_failed, total_skipped, total_errors)

        with col_metrics:
            m1, m2, m3, m4, m5 = st.columns(5)
            m1.metric("Total runs", total_runs, border=True)
            m2.metric("Average pass rate", f"{avg_pass_rate:.1f}%", border=True)
            m3.metric("Total passed", total_passed, border=True)
            m4.metric("Total failed", total_failed, border=True)
            m5.metric("Total skipped", total_skipped, border=True)

        col_trend, col_coverage = st.columns([2, 1])
        with col_trend:
            st.markdown("**Health trend** - pass rate across runs over time")
            st.caption("Pass rate = passed / all tests (skipped included).")
            if total_runs > 1:
                chart = build_run_history_chart(filtered_runs, include_flaky_markers=False)
                st.plotly_chart(chart, use_container_width=True)
            else:
                st.info(
                    f"1 run recorded: pass rate {avg_pass_rate:.1f}% "
                    f"({total_passed} passed, {total_failed} failed, {total_skipped} skipped). "
                    "The trend chart appears once you have **2 or more** test runs recorded.",
                    icon=":material/info:",
                )

        with col_coverage:
            st.markdown("**Coverage by story** - status at a glance")
            test_plan_state = self._get_test_plan_state()
            stories = build_story_confidence(
                current_evidence_dir if current_evidence_dir else Path("."),
                test_plan_state=test_plan_state,
            )
            if stories:
                import plotly.graph_objects as go

                st.caption("Counts stories, not tests. A story is marked 'Has failures' when any of its tests failed.")
                pie_labels, pie_values, pie_colors, ring_caption = coverage_ring(stories, test_plan_state)
                if ring_caption:
                    st.caption(ring_caption)
                fig = go.Figure(
                    data=[
                        go.Pie(
                            labels=pie_labels,
                            values=pie_values,
                            marker_colors=pie_colors,
                            hole=0.6,
                            textinfo="percent",
                            domain={"x": [0, 1], "y": [0.24, 1.0]},
                        )
                    ]
                )
                fig.update_layout(
                    margin={"t": 0, "b": 0, "l": 0, "r": 0},
                    height=340,
                    showlegend=True,
                    legend={
                        "orientation": "h",
                        "yanchor": "bottom",
                        "y": 0.0,
                        "xanchor": "center",
                        "x": 0.5,
                    },
                    font={"family": EVIDENCE_FONT_FAMILY, "color": "#e2e8f0"},
                )
                st.plotly_chart(fig, use_container_width=True)
            else:
                st.caption("No story coverage data yet.")

        flaky = get_flaky_tests(filtered_runs)
        if flaky:
            with st.expander(f"Flaky tests ({len(flaky)})", icon=":material/warning:", expanded=True):
                rows = []
                for test_name, counts in flaky:
                    p = counts.get("passed", 0)
                    f = counts.get("failed", 0)
                    t = p + f
                    rows.append(
                        {
                            "Test": test_name.replace("[chromium]", ""),
                            "Passed": p,
                            "Failed": f,
                            "Flakiness": f"{(f / t):.0%}" if t else "-",
                        }
                    )
                st.dataframe(rows, width="stretch", hide_index=True)

    # ── Level 2: Advanced Search ─────────────────────────────────────────

    def _render_advanced_search(self, sidecars: list[Path]) -> None:
        st.subheader("Search tests", icon=":material/search:")

        index = self._get_evidence_index_v2(str(self.base_dir))
        filter_opts = index.get_filter_options()

        # Always-visible controls
        col_search, col_status, col_refresh = st.columns([3, 1, 1])
        with col_search:
            query = st.text_input(
                "Search (test name, step label, condition…)",
                key="search_query",
                placeholder="e.g.  cart  or  TC01.05",
            )
        with col_status:
            status_filter = st.selectbox(
                "Status",
                ["All"] + filter_opts.statuses,
                key="filter_status",
            )
        with col_refresh:
            st.markdown("<div style='padding-top:28px;'>", unsafe_allow_html=True)
            if st.button(
                "Refresh",
                icon=":material/refresh:",
                width="stretch",
                help="Re-index evidence files from disk",
            ):
                index.build_or_refresh(force=True)
                st.rerun()
            st.markdown("</div>", unsafe_allow_html=True)

        # Less-used filters collapsed; export gets its own place (d-0347).
        with st.expander("More filters", icon=":material/filter_alt:"):
            f1, f2, f3 = st.columns(3)
            with f1:
                domain_filter = st.selectbox("Domain", ["All"] + filter_opts.domains, key="filter_domain")
            with f2:
                prefix_filter = st.selectbox(
                    "Test case prefix", ["All"] + filter_opts.condition_prefixes, key="filter_prefix"
                )
            with f3:
                locator = st.text_input(
                    "Locator (e.g. .text-center, #submit)",
                    key="search_locator",
                    placeholder=".text-center",
                )

        render_export_downloads(
            index,
            query=query,
            status=status_filter if status_filter != "All" else None,
            url_domain=domain_filter if domain_filter != "All" else None,
            condition_prefix=prefix_filter if prefix_filter != "All" else None,
        )

        results = index.search(
            query=query,
            status=status_filter if status_filter != "All" else None,
            url_domain=domain_filter if domain_filter != "All" else None,
            condition_prefix=prefix_filter if prefix_filter != "All" else None,
            locator=locator if locator else None,
            limit=200,
        )

        st.caption(f"{len(results)} of {filter_opts.total_indexed} tests indexed.")
        if not results:
            st.info("No evidence matches your search.", icon=":material/info:")
            return

        df_data = []
        for i, r in enumerate(results):
            df_data.append(
                {
                    "Status": _status_word(r.status),
                    "Test": r.test_name.replace("[chromium]", ""),
                    "Test case": r.condition_ref,
                    "Last Run": _format_indexed_at(r.indexed_at),
                    "Pack": _short_package_name(r.test_package),
                    "_idx": i,
                }
            )

        df = pd.DataFrame(df_data)
        st.caption("Select a row to open the full test record below.")
        event = st.dataframe(
            df.drop(columns=["_idx"]),
            width="stretch",
            selection_mode="single-row",
            on_select="rerun",
            hide_index=True,
            column_config={
                "Status": st.column_config.TextColumn("Status", width="small"),
                "Test": st.column_config.TextColumn("Test", width="large"),
                "Test case": st.column_config.TextColumn("Test case", width="small"),
                "Last Run": st.column_config.TextColumn("Last Run", width="small"),
                "Pack": st.column_config.TextColumn("Pack", width="medium"),
            },
        )

        selected_idx = None
        if event and event.get("selection") and event["selection"].get("rows"):
            selected_idx = int(df.iloc[event["selection"]["rows"][0]]["_idx"])

        if selected_idx is not None:
            selected = results[selected_idx]
            self._render_single_test_view(selected, index)

    # ── Level 3: Single Test View ────────────────────────────────────────

    def _render_single_test_view(self, selected_result: Any, index: EvidenceIndex) -> None:
        st.divider()
        clean_name = selected_result.test_name.replace("[chromium]", "").strip()
        st.subheader(clean_name, icon=":material/search:")
        st.caption(
            f"URL: {selected_result.page_url}  "
            f"|  Story: {selected_result.story_ref}  "
            f"|  Pack: {_short_package_name(selected_result.test_package)}"
        )

        debug_tab, overlay_tab, history_tab = st.tabs(["Execution detail", "Annotated overlay", "Run history"])

        sidecar_path = index.get_test_package_path(selected_result.sidecar_path)

        with debug_tab:
            if not sidecar_path.exists():
                st.warning(
                    f"The saved evidence file for this test is missing: `{selected_result.sidecar_path}`",
                    icon=":material/warning:",
                )
            else:
                try:
                    html = generate_annotated_journey(
                        sidecar_path=sidecar_path,
                        title=clean_name,
                        bug_report_mode=False,
                    )
                    st.html(html)

                    # Single clear export button
                    text_report = generate_annotated_journey(
                        sidecar_path=sidecar_path,
                        title=clean_name,
                        bug_report_mode=True,
                    )
                    filename = clean_name.replace(" ", "_")
                    st.download_button(
                        label="Download bug report (.txt)",
                        data=text_report,
                        file_name=f"{filename}_bug_report.txt",
                        mime="text/plain",
                        key="btn_download_bug",
                        icon=":material/download:",
                        help="Ready to paste into Jira or email.",
                    )
                except Exception as e:
                    st.error(f"Failed to render evidence: {e}", icon=":material/error:")

        with overlay_tab:
            self._render_annotated_overlay(sidecar_path, clean_name)

        with history_tab:
            self._render_test_run_history(
                selected_result.test_name,
                selected_package=str(getattr(selected_result, "test_package", "") or ""),
            )

    def _render_annotated_overlay(self, sidecar_path: Path, clean_name: str) -> None:
        """Render the annotated overlay: every step's marker on its own frame.

        The overlay draws a marker on the frame the step was measured in, so a
        marker can never land on a different element than the one the test
        touched. Streamlit's ``st.html`` strips SVG/script, so the viewer is
        embedded with ``st.iframe``. The HTML is generated by our own renderer
        and every sidecar string is HTML-escaped or JSON-escaped for scripts
        (``json_for_script``); no sidecar text can run as code.
        """
        if not sidecar_path.exists():
            st.warning(
                f"The saved evidence file for this test is missing: `{sidecar_path}`",
                icon=":material/warning:",
            )
            return
        st.caption("Each screenshot shows one step. The marker's number is the step number, not a click count.")
        try:
            html = generate_annotated_screenshot(
                sidecar_path=sidecar_path,
                title=clean_name,
                max_width=EMBED_PREVIEW_MAX_WIDTH,
            )
            _embed_interactive_html(
                html,
                height=_OVERLAY_EMBED_HEIGHT,
                alt=f"Annotated overlay for {clean_name}",
            )
        except Exception as e:
            st.error(f"Failed to render the evidence overlay: {e}", icon=":material/error:")

    # ── Suite Heatmap tab ─────────────────────────────────────────────────

    def _render_suite_heatmap(self, evidence_dir: Path | None) -> None:
        """Where test steps ran on each page across the suite (the Tier 3 heatmap)."""
        st.subheader("Suite heatmap", icon=":material/photo_library:")
        st.caption(
            "Where the test steps ran on this page. Each circle marks an element that a test clicked, "
            "filled, or checked. The number in a circle is how many different tests used that element; "
            "the colour is the result. A page can be reached without a circle, so this is not page "
            "coverage. Steps that ran after an earlier failure are marked After failure and are not "
            "counted as Passed. If tests saw the page at different heights, each height has its own "
            "screenshot."
        )

        if evidence_dir is None:
            st.info(
                "No heatmap data yet. Run a suite from Run & Fix to record what each test saw.",
                icon=":material/info:",
            )
            return
        st.caption(f"Showing package: `{_short_package_name(evidence_dir.parent.name)}`")

        urls = list_evidence_urls(evidence_dir)
        if not urls:
            st.info("No pages were recorded in this run's evidence yet.", icon=":material/info:")
            return

        page_url = st.selectbox("Page", options=urls, key="suite_heatmap_page")
        try:
            html = generate_suite_heatmap(
                evidence_dir=evidence_dir,
                page_url=page_url,
                max_width=EMBED_PREVIEW_MAX_WIDTH,
            )
            _embed_interactive_html(
                html,
                height=_HEATMAP_EMBED_HEIGHT,
                alt=f"Suite heatmap for {page_url}",
            )
        except Exception as e:
            st.error(f"Failed to render the suite heatmap: {e}", icon=":material/error:")

    def _render_test_run_history(self, test_name: str, selected_package: str = "") -> None:
        from src.run_result_persistence import load_all_executions

        runs = load_all_executions(get_storage().generated_tests_dir())
        history_data = _history_rows_for_test(test_name, runs)

        if not history_data:
            st.info(
                "No earlier runs of this test are recorded yet. Run the suite again to build a history here.",
                icon=":material/info:",
            )
            return

        package_keys = sorted({str(row["Package Key"]) for row in history_data if row.get("Package Key")})
        can_scope = len(package_keys) >= 2 and bool(selected_package) and selected_package in package_keys
        scope = "all"
        if can_scope:
            all_label = f"All packages ({len(package_keys)})"
            choice = st.radio(
                "Scope",
                [all_label, "This package"],
                horizontal=True,
                key=f"run_history_scope_{_base_test_name(test_name)}",
            )
            scope = "package" if choice == "This package" else "all"

        visible_rows = [
            row for row in history_data if scope == "all" or str(row.get("Package Key") or "") == selected_package
        ]

        storage = get_storage()
        workspace = str(getattr(storage, "workspace", "default") or "default")
        source = f"Source: workspace run ledger (run_results.sqlite) - workspace {workspace}"
        run_word = "run" if len(visible_rows) == 1 else "runs"
        package_word = "package" if len(package_keys) == 1 else "packages"
        if scope == "package":
            source += f", showing this package ({selected_package}), {len(visible_rows)} {run_word}."
        elif len(package_keys) >= 2:
            source += f", showing all packages ({len(package_keys)} {package_word}), {len(visible_rows)} {run_word}."
        else:
            source += f", {len(package_keys)} {package_word}, {len(visible_rows)} {run_word}."
        st.caption(source)

        chart_df = pd.DataFrame(
            [
                {
                    "Run date": row["Run Date"],
                    "Duration (seconds)": float(row["Duration (s)"] or 0.0),
                    "Status": _status_word(str(row["Status"])),
                    "Package": row["Package"],
                }
                for row in visible_rows
            ]
        )
        import plotly.express as px

        fig = px.bar(
            chart_df,
            x="Run date",
            y="Duration (seconds)",
            color="Status",
            color_discrete_map={
                "Passed": "#10b981",
                "Failed": "#ef4444",
                "Skipped": "#94a3b8",
                "Error": "#f97316",
                "Partial pass": "#f59e0b",
            },
            hover_data=["Package"],
            title=f"Test history - {test_name.replace('[chromium]', '').strip()}",
        )
        fig.update_layout(margin={"t": 40, "b": 0, "l": 0, "r": 0}, font={"family": EVIDENCE_FONT_FAMILY})
        # A single run must show its date label, not a one-microsecond date axis.
        fig.update_xaxes(type="category")
        st.plotly_chart(fig, use_container_width=True)

        st.caption("Runs for this test:")
        display_rows = [
            {
                "Run date": row["Run Date"],
                "Package": row["Package"],
                "Status": _status_word(str(row["Status"])),
                "Duration": f"{float(row['Duration (s)'] or 0.0):.1f}s",
                "Error": row["Error"],
            }
            for row in visible_rows
        ]
        st.dataframe(display_rows, width="stretch", hide_index=True)

    # ── Coverage Heatmap tab ─────────────────────────────────────────────

    def _render_coverage_heatmap(self, evidence_dir: Path | None) -> None:
        st.subheader("Story coverage overview", icon=":material/timeline:")

        if evidence_dir is None:
            st.info(
                "No heatmap data yet. Run a suite from Run & Fix to record what each test saw.",
                icon=":material/info:",
            )
            return
        st.caption(f"Showing package: `{_short_package_name(evidence_dir.parent.name)}`")

        test_plan_state = self._get_test_plan_state()
        stories = build_story_confidence(
            evidence_dir,
            test_plan_state=test_plan_state,
        )
        if not stories:
            st.info(
                "No story results yet. Run a suite from Run & Fix to record what each test saw.",
                icon=":material/info:",
            )
            return

        total = len(stories)
        counts = story_level_counts(stories)
        if total == 1:
            st.caption("Each block is one story. This run has one story, so the chart has one block.")
        else:
            st.caption(f"Each block is one story. This run has {total} stories.")
        if test_plan_state is None:
            m1, m3, m4, m5 = st.columns(4)
        else:
            m1, m2, m3, m4, m5 = st.columns(5)
            m2.metric("Tester confirmed", counts["confirmed"], border=True)
        m1.metric("Total stories", total, border=True)
        m3.metric("Has failures", counts["gaps"], border=True)
        m4.metric("Passed, not yet reviewed", counts["unreviewed"], border=True)
        m5.metric("Skipped, not covered", counts["skipped"], border=True)

        st.markdown(story_overview_explanation(stories))
        st.caption(
            "Colour key: dark green = tester confirmed; pale green = passed, not yet reviewed; "
            "pink = has failures; grey = only skipped; amber = partly covered."
        )
        fig = build_confidence_heatmap(stories, show_guide=False)
        st.plotly_chart(fig, use_container_width=True)

        for story in stories:
            if story.tests:
                parts = [
                    f"{ref} {_status_word(status)}" if ref else _status_word(status)
                    for ref, _name, status in story.tests
                ]
                st.markdown(f"**{story.story_ref} tests:** " + " | ".join(parts))

        with st.expander("Story detail table"):
            st.dataframe(
                [
                    {
                        "Story": s.story_ref,
                        "Status": story_level_label(s.level),
                        "Passed": s.passed_conditions,
                        "Failed": s.failed_conditions,
                        "Skipped": s.skipped_conditions,
                    }
                    for s in stories
                ],
                width="stretch",
                hide_index=True,
            )

    # ── Gantt Timeline tab ───────────────────────────────────────────────

    def _render_gantt_timeline(self, evidence_dir: Path | None) -> None:
        """Test durations (call time): one bar per test from its sidecar (t-1951).

        Not a timeline: the sidecar records no start time and no setup/teardown,
        so the old chart's cumulative starts and 'total' axis were invented.
        """
        st.subheader("Test durations", icon=":material/timer:")
        st.caption(
            "How long each test took to run. Use this to estimate how long a rerun will take. "
            "The time covers the test's own steps, not browser start-up or teardown."
        )

        if evidence_dir is None:
            st.info(
                "No test durations yet. Run a suite from Run & Fix to record how long each test took.",
                icon=":material/info:",
            )
            return
        st.caption(f"Showing package: `{_short_package_name(evidence_dir.parent.name)}`")

        entries = load_gantt_entries(evidence_dir)
        if not entries:
            st.info(
                "No duration data yet. Run a suite from Run & Fix to record how long each test took.",
                icon=":material/info:",
            )
            return

        condition_meta: dict[str, dict[str, str]] = {}
        plan = st.session_state.get("test_plan")
        if plan is not None:
            for c in plan.conditions:
                condition_meta[c.id] = {
                    "type": c.type,
                    "sprint": getattr(plan, "sprint", "Backlog"),
                    "source": c.src,
                }
        total_expected = len(plan.conditions) if plan is not None and condition_meta else None
        fastest, slowest, coverage = build_gantt_summary_sentences(entries, total_expected=total_expected)

        from src.usage_meter import FreeTierLimitError, UsageMeter

        try:
            UsageMeter().assert_export_allowed("durations_csv")
        except FreeTierLimitError as exc:
            st.caption(str(exc))
        else:
            durations_csv = build_durations_csv(entries)
            durations_hash = hashlib.sha256(durations_csv.encode("utf-8")).hexdigest()
            st.download_button(
                "Export durations (CSV)",
                data=durations_csv,
                file_name="test_durations.csv",
                mime="text/csv",
                key="btn_export_durations",
                on_click=_record_export,
                args=("durations_csv", "test_durations.csv", durations_hash),
                help="Downloads the fastest/slowest summary and every test's time as a spreadsheet-ready CSV.",
                icon=":material/download:",
            )

        if condition_meta:
            col_group, col_summary = st.columns([1, 3])
            with col_group:
                group_mode = st.selectbox(
                    "Group by",
                    options=["condition_type", "sprint", "source"],
                    format_func=lambda mode: {
                        "condition_type": "Test case type",
                        "sprint": "Sprint",
                        "source": "Source",
                    }.get(mode, mode),
                    key="gantt_group_mode",
                    help="Re-arrange the chart rows by this attribute.",
                )
                st.markdown(f"- {fastest}")
                st.markdown(f"- {slowest}")
                st.markdown(f"- {coverage}")
            with col_summary:
                fig = build_gantt_chart(
                    entries,
                    grouping_mode=group_mode,  # type: ignore[arg-type]
                    condition_meta=condition_meta,
                )
                st.plotly_chart(fig, use_container_width=True)
        else:
            # No test plan in this session: there is nothing to group by, so the
            # Group by control is not shown (it used to show one "unknown" row).
            st.markdown(f"- {fastest}")
            st.markdown(f"- {slowest}")
            st.markdown(f"- {coverage}")
            fig = build_gantt_chart(entries)
            st.plotly_chart(fig, use_container_width=True)

        with st.expander("Raw timing data", icon=":material/table_chart:"):
            st.dataframe(
                sorted(
                    [
                        {
                            "Test case": e.condition_ref,
                            "Status": _status_word(e.status),
                            "Duration (seconds)": round(e.duration_s, 2),
                            "Test": e.test_name.replace("[chromium]", ""),
                        }
                        for e in entries
                    ],
                    key=lambda r: float(r["Duration (seconds)"]),  # type: ignore[arg-type, return-value]
                    reverse=True,
                ),
                width="stretch",
                hide_index=True,
            )

    # ── Shared helpers ───────────────────────────────────────────────────

    @staticmethod
    @st.cache_resource
    def _get_evidence_index_v2(base_dir: str = "") -> EvidenceIndex:
        """Return a cached EvidenceIndex for this viewer's base dir, refreshed incrementally."""
        index = EvidenceIndex()
        index.build_or_refresh(base_dir=Path(base_dir) if base_dir else None)
        return index

    @staticmethod
    def _get_test_plan_state() -> dict[str, list[str]] | None:
        if st.session_state.get("test_plan"):
            return {"confirmed_ids": list(st.session_state.test_plan.reviewed_ids)}
        return None

    def _filter_runs_by_package(self, runs: list, scope: str) -> list:
        if scope == "All":
            return runs
        return [r for r in runs if r.test_package == scope]
