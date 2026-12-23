"""Run comparison view — pick two runs of a package and see per-test changes."""

from __future__ import annotations

import re

import streamlit as st

from src.pipeline_artifact_manager import find_existing_packages
from src.run_result_persistence import PersistedRunResult, load_all_executions
from src.storage import get_storage

_STATUS_WORDS = {
    "passed": "Passed",
    "failed": "Failed",
    "skipped": "Skipped",
    "error": "Error",
    "partial_pass": "Partial pass",
    "missing": "Missing",
}


def _status_word(status: str) -> str:
    value = str(status or "").strip()
    return _STATUS_WORDS.get(value.lower().replace(" ", "_"), value.replace("_", " ").title())


def _run_short_label(run: PersistedRunResult) -> str:
    """Readable date and time from a run id or recorded timestamp."""
    ts = run.created_at or run.run_id
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})T?[\s_-]?(\d{2}):?(\d{2})", ts)
    if m:
        _y, mo, d, h, mi = m.groups()
        return f"{mo}-{d} {h}:{mi}"
    return ts[:16]


def _run_label(run: PersistedRunResult) -> str:
    """Human-readable run label: date, time, and counts in words."""
    return f"{_run_short_label(run)} - {run.passed} passed, {run.failed} failed, {run.skipped} skipped / {run.total}"


def _delta_label(sa: str, sb: str) -> str:
    if sa == sb:
        return "Same"
    if sb == "passed":
        return "Fixed"
    if sa == "passed":
        return "Regressed"
    return "Changed"


class RunComparison:
    """Compare two runs of the same package, per test."""

    def __init__(self) -> None:
        self._generated_tests_dir = get_storage().generated_tests_dir()

    def render(self) -> None:
        packages = find_existing_packages(self._generated_tests_dir)
        if not packages:
            return

        st.divider()
        st.subheader("Compare runs", icon=":material/compare_arrows:")
        st.caption("Pick a package and two runs. Each test's status in both runs is shown with what changed.")

        pkg_names = [p.package_name for p in packages]
        selected = st.selectbox("Package", pkg_names, key="compare_package_selector")

        # t-2150: compare every execution, not only each package's latest row.
        all_runs = load_all_executions()
        runs = [r for r in all_runs if str(r.test_package or "").replace("\\", "/").endswith(f"/{selected}")]
        if len(runs) < 2:
            st.info(
                f"Need at least two saved runs of this package to compare (found {len(runs)}). "
                "Run the suite from Run & Fix to add a run.",
                icon=":material/info:",
            )
            return
        runs_sorted = sorted(
            runs,
            key=lambda r: (r.created_at or r.run_id, r.run_id, r.execution_id or 0),
            reverse=True,
        )
        labels = [_run_label(r) for r in runs_sorted]

        col_a, col_b = st.columns(2)
        with col_a:
            idx_a = st.selectbox(
                "Run A",
                range(len(labels)),
                format_func=lambda i: labels[i],
                index=min(1, len(labels) - 1),
                key="compare_run_a",
            )
        with col_b:
            idx_b = st.selectbox(
                "Run B",
                range(len(labels)),
                format_func=lambda i: labels[i],
                index=0,
                key="compare_run_b",
            )
        if idx_a == idx_b:
            st.warning("Run A and Run B are the same run - pick two different runs.", icon=":material/warning:")
            return
        run_a = runs_sorted[idx_a]
        run_b = runs_sorted[idx_b]

        status_a = {r.name: r.status for r in run_a.results}
        status_b = {r.name: r.status for r in run_b.results}
        all_tests = sorted(set(status_a) | set(status_b))

        rows: list[dict[str, str]] = []
        for name in all_tests:
            sa = status_a.get(name, "missing")
            sb = status_b.get(name, "missing")
            rows.append(
                {
                    "Test": name,
                    f"A - {_run_short_label(run_a)}": _status_word(sa),
                    f"B - {_run_short_label(run_b)}": _status_word(sb),
                    "Change": _delta_label(sa, sb),
                }
            )
        st.dataframe(rows, width="stretch", hide_index=True)

        changed = [r for r in rows if r["Change"] != "Same"]
        fixed = sum(1 for r in rows if r["Change"] == "Fixed")
        regressed = sum(1 for r in rows if r["Change"] == "Regressed")
        c1, c2, c3 = st.columns(3)
        c1.metric("Changed", len(changed), border=True)
        c2.metric("Fixed", fixed, border=True)
        c3.metric("Regressed", regressed, border=True)


def _status_label(run: PersistedRunResult) -> str:
    return f"{run.passed} passed, {run.failed} failed"
