"""d-0359 / d-0361: skipped tests are named (-rs) and only explicitly allowed skips pass.

The allowlist lives in tests/known_skips.txt; tests/conftest.py records skipped
reports and fails the session for any skip not on the list, warning about stale
entries that no longer skip. These tests run the real pytest session in a temp
directory (copied conftest + pytest.ini + known_skips.txt) so the exit status and
the -rs output are what a developer or CI actually sees.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFTEST = REPO_ROOT / "tests" / "conftest.py"
REAL_KNOWN_SKIPS = REPO_ROOT / "tests" / "known_skips.txt"
PYTEST_INI = REPO_ROOT / "pytest.ini"


def _write_defects(tmp_path: Path, states: dict[str, str]) -> Path:
    path = tmp_path / "defects.json"
    payload = {"defects": {key: {"state": state} for key, state in states.items()}}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _mini_project(tmp_path: Path, test_body: str, known_lines: list[str] | None = None) -> Path:
    """A temp pytest root: copied conftest/pytest.ini, a probe test, allowlist and open defects."""
    shutil.copy2(CONFTEST, tmp_path / "conftest.py")
    shutil.copy2(PYTEST_INI, tmp_path / "pytest.ini")
    (tmp_path / "known_skips.txt").write_text(
        "\n".join(known_lines if known_lines is not None else []) + "\n", encoding="utf-8"
    )
    _write_defects(tmp_path, {"d-0364": "open", "d-0365": "open"})
    test_file = tmp_path / "test_probe.py"
    test_file.write_text(test_body, encoding="utf-8")
    return test_file


def _run_child(tmp_path: Path, test_file: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    # The mini project's own defects record (the real clowder store is never consulted here).
    env["TANCAT_DEFECTS_FILE"] = str(tmp_path / "defects.json")
    return subprocess.run(
        [sys.executable, "-m", "pytest", str(test_file), "-q", "-p", "no:cacheprovider"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )


def test_pytest_ini_always_asks_for_skipped_tests_and_reasons() -> None:
    text = PYTEST_INI.read_text(encoding="utf-8")
    addopts = text.split("addopts =", 1)[1].split("norecursedirs", 1)[0]
    assert "-rs" in addopts.split(), f"pytest.ini addopts does not carry -rs: {addopts!r}"


def test_the_committed_allowlist_names_the_two_expected_skips_and_defects() -> None:
    from tests.conftest import load_known_skips

    known = load_known_skips(REAL_KNOWN_SKIPS)
    assert set(known) == {
        "tests/test_heldout_split.py::TestSplitIsRecordedOnEveryFigure::test_a_recorded_met_verdict_must_name_a_cell_that_exists",
        "tests/test_learning_impact.py::test_resolver_ab_downweights_wrong_pick_on_own_step",
    }
    assert {entry.defect for entry in known.values()} == {"d-0364", "d-0365"}
    assert all(entry.reason.strip() for entry in known.values())


def test_an_allowlist_line_without_a_defect_id_is_rejected(tmp_path: Path) -> None:
    from tests.conftest import KnownSkipsError, load_known_skips

    bad = tmp_path / "known_skips.txt"
    bad.write_text("test_probe.py::test_now_runs | a reason without a defect\n", encoding="utf-8")
    with pytest.raises(KnownSkipsError, match="defect"):
        load_known_skips(bad)
    bad.write_text("test_probe.py::test_now_runs - old style without a defect\n", encoding="utf-8")
    with pytest.raises(KnownSkipsError, match="defect"):
        load_known_skips(bad)


def test_a_malformed_allowlist_line_fails_the_session(tmp_path: Path) -> None:
    test_file = _mini_project(
        tmp_path,
        "def test_now_runs():\n    assert True\n",
        known_lines=["test_probe.py::test_now_runs | reason with no defect id"],
    )
    result = _run_child(tmp_path, test_file)
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "allowlist is invalid" in output, output
    assert "defect" in output.lower(), output


def test_a_planted_skip_not_in_the_list_fails_the_session(tmp_path: Path) -> None:
    test_file = _mini_project(
        tmp_path,
        "import pytest\n\ndef test_planted_skip():\n    pytest.skip('planted skip reason')\n",
        known_lines=[],
    )
    result = _run_child(tmp_path, test_file)
    output = result.stdout + result.stderr
    assert result.returncode != 0, f"a skip not on the list passed:\n{output}"
    assert "Known-skips gate:" in output, output
    assert "test_probe.py::test_planted_skip" in output, output
    assert "planted skip reason" in output, output


def test_an_allowlisted_skip_passes_and_is_named_by_minus_rs(tmp_path: Path) -> None:
    test_file = _mini_project(
        tmp_path,
        "import pytest\n\ndef test_allowed_skip():\n    pytest.skip('allowed skip reason')\n",
        known_lines=["test_probe.py::test_allowed_skip | explicit allowance for this test | d-0364"],
    )
    result = _run_child(tmp_path, test_file)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    # -rs (from the copied pytest.ini, no flag on the command line) names the skip and reason.
    assert "SKIPPED" in output and "allowed skip reason" in output, output
    assert "stale" not in output.lower(), output


def test_a_stale_allowlist_entry_warns(tmp_path: Path) -> None:
    test_file = _mini_project(
        tmp_path,
        "def test_now_runs():\n    assert True\n",
        known_lines=["test_probe.py::test_gone | old skip no longer happens | d-0364"],
    )
    result = _run_child(tmp_path, test_file)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "stale" in output.lower(), output
    assert "test_probe.py::test_gone" in output, output


def test_a_closed_defect_for_an_allowlisted_skip_warns(tmp_path: Path) -> None:
    test_file = _mini_project(
        tmp_path,
        "import pytest\n\ndef test_allowed_skip():\n    pytest.skip('allowed skip reason')\n",
        known_lines=["test_probe.py::test_allowed_skip | explicit allowance for this test | d-0364"],
    )
    _write_defects(tmp_path, {"d-0364": "fixed"})
    result = _run_child(tmp_path, test_file)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "WARNING" in output, output
    assert "defect d-0364" in output and "not open" in output and "fixed" in output, output
    assert "test_probe.py::test_allowed_skip" in output, output


def test_the_three_mock_scrape_tests_have_no_silent_skip() -> None:
    source = (REPO_ROOT / "tests" / "integration" / "test_pipeline_end_to_end.py").read_text(encoding="utf-8")
    assert "pytest.skip" not in source, "a mock-site scrape error can hide as a skip again (d-0363)"
