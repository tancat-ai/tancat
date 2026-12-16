"""Utilities for building pytest run commands in the Streamlit UI flow."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol


class RunTestRecord(Protocol):
    """Protocol for minimal per-test run result data."""

    name: str
    status: str
    file_path: str


def get_failed_nodeids(run_results: Sequence[RunTestRecord] | None) -> list[str]:
    """Return unique pytest nodeids for tests that failed in the previous run."""
    if run_results is None:
        return []

    nodeids: list[str] = []
    seen: set[str] = set()
    for result in run_results:
        if result.status.lower() not in {"failed", "error"}:
            continue
        nodeid = f"{result.file_path}::{result.name}"
        if nodeid in seen:
            continue
        seen.add(nodeid)
        nodeids.append(nodeid)
    return nodeids


def extract_failed_nodeids_from_raw_output(raw_output: str) -> list[str]:
    """Extract failed nodeids directly from raw pytest output lines."""
    failed_line_pattern = re.compile(r"(\S+\.py::\S+)\s+FAILED")
    nodeids: list[str] = []
    seen: set[str] = set()
    for line in raw_output.splitlines():
        match = failed_line_pattern.search(line)
        if match is None:
            continue
        nodeid = match.group(1)
        if nodeid in seen:
            continue
        seen.add(nodeid)
        nodeids.append(nodeid)
    return nodeids


def build_pytest_run_command(
    saved_path: str,
    failed_nodeids: Sequence[str] | None = None,
    match: str = "",
) -> list[str]:
    """Build the pytest command for full or failed-only execution in the UI flow.

    --durations=0 shows the "slowest durations" section after test execution,
    which the output parser uses to capture individual test durations.

    *match* (t-1783) narrows the run with pytest's ``-k`` - the headless
    ``tancat run-tests --test NAME`` path needs one named test without inventing
    a second pytest command line.
    """
    package_path_for_config = Path(saved_path) if Path(saved_path).is_dir() else Path(saved_path).parent
    command = [
        "pytest",
        "-o",
        "addopts=",
        "-o",
        "norecursedirs=.git .venv",
        "-o",
        f"pythonpath={str(package_path_for_config)}",
        "--confcutdir",
        str(package_path_for_config),
        "--browser=chromium",
        "--screenshot=only-on-failure",
        "--durations=0",
        "--timeout=120",
        "-v",
        "--tb=short",
    ]
    if failed_nodeids:
        command.extend(failed_nodeids)
    else:
        command.append(saved_path)
    if match:
        command.extend(["-k", match])
    # A run package writes pytest's own junit.xml into the run's report/ folder.
    from src.paths import run_paths_for_package

    package_path = Path(saved_path) if Path(saved_path).is_dir() else Path(saved_path).parent
    run_paths = run_paths_for_package(package_path)
    if run_paths is not None:
        try:
            run_paths.report_dir.mkdir(parents=True, exist_ok=True)
            command.extend(["--junitxml", str(run_paths.junit_path)])
        except OSError:
            pass
    return command
