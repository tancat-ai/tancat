"""Tests for generated-package execution service."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any
from unittest.mock import patch

import pytest

from src.pipeline_run_service import (
    PipelineRunService,
    count_generated_tests,
    resolve_test_timeout,
)
from src.pytest_output_parser import RunResult, TestResult


@pytest.fixture(autouse=True)
def _no_free_tier_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests are about the run service, not the tier.

    The suite's licence now comes from its isolated data folder, which holds none - so the
    product is Free and the five-run cap bites a test that runs the service a few times. Before
    the isolation that cap was hidden by this machine's own Pro licence, which is exactly the
    kind of dependence the isolation was meant to remove. Enforcement is off here; the cap has
    its own tests in tests/test_usage_meter.py.
    """
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "0")


def test_run_saved_test_executes_pytest_module_and_parses_output() -> None:
    service = PipelineRunService()
    stdout = """
generated_tests/test_demo.py::test_checkout PASSED [100%]
============================== 1 passed in 1.20s ==============================
"""

    with patch("src.pipeline_run_service.subprocess.run") as mock_run:
        mock_run.return_value = CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")
        result = service.run_saved_test("generated_tests/test_demo.py", cwd=".")

    assert result.command[:3] == ["python", "-m", "pytest"] or result.command[1:3] == ["-m", "pytest"]
    assert result.run_result.passed == 1
    assert "test_checkout PASSED" in result.display_output
    assert result.return_code == 0


def test_run_saved_test_pins_utf8_decoding() -> None:
    """The decode must be explicit, not the interpreter's locale default.

    On Linux (CI) ``text=True`` already defaults to UTF-8, so a byte test alone
    cannot catch a regression there. This asserts the kwargs the fix added, so
    the Windows behaviour stays covered on every platform.
    """
    service = PipelineRunService()

    with patch("src.pipeline_run_service.subprocess.run") as mock_run:
        mock_run.return_value = CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        service.run_saved_test("generated_tests/test_demo.py", cwd=".")

    kwargs = mock_run.call_args.kwargs
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["errors"] == "replace"


def test_run_saved_test_survives_non_cp1252_bytes_and_parses_results() -> None:
    """A byte outside cp1252 in the output must not crash the run (t-0714).

    The demo rehearsal (t-0706) hit a 0x81 byte in a pytest traceback: on
    Windows ``text=True`` decoded it with the locale codec (cp1252) and the
    reader thread raised UnicodeDecodeError, so Run & Fix parsed 0 tests. The
    child below writes that byte to stdout followed by a normal "1 passed"
    pytest summary; the service must still return the real result.
    """
    service = PipelineRunService()
    real_run = subprocess.run
    # ``chr(0x81).encode('utf-8')`` is C2 81: byte 0x81 is undefined in cp1252
    # (the exact shape of the t-0706 crash).
    child = (
        "import sys\n"
        "sys.stdout.buffer.write(chr(0x81).encode('utf-8'))\n"
        "sys.stdout.flush()\n"
        "print()\n"
        "print('generated_tests/test_demo.py::test_probe PASSED [100%]')\n"
        "print('=' * 30 + ' 1 passed in 0.01s ' + '=' * 30)\n"
    )

    def run_child(_command: list[str], **kwargs: Any) -> Any:
        # Exercise the real subprocess decode path, with the service's kwargs,
        # but with a child that emits the offending byte.
        return real_run([sys.executable, "-c", child], **kwargs)

    with patch("src.pipeline_run_service.subprocess.run", run_child):
        result = service.run_saved_test("generated_tests/test_demo.py", cwd=".")

    assert result.return_code == 0
    assert result.run_result.total == 1
    assert result.run_result.passed == 1
    assert "test_probe PASSED" in result.display_output


def test_run_saved_test_uses_failed_only_rerun_when_requested() -> None:
    service = PipelineRunService()
    previous_run = RunResult(
        results=[
            TestResult(
                name="test_checkout[chromium]",
                status="failed",
                duration=0.0,
                error_message="boom",
                file_path="generated_tests/test_demo.py",
            )
        ]
    )

    with patch("src.pipeline_run_service.subprocess.run") as mock_run:
        mock_run.return_value = CompletedProcess(args=[], returncode=1, stdout="", stderr="")
        result = service.run_saved_test(
            "generated_tests/test_demo.py",
            rerun_failed_only=True,
            previous_run=previous_run,
            cwd=".",
        )

    assert "generated_tests/test_demo.py::test_checkout[chromium]" in result.command


def test_run_saved_test_chains_suite_flows_when_persisting() -> None:
    """AI-042-F3: a real (persisting) run chains the package's suite flows —
    the UI/CLI product-path hook (within-test flows come from the conftest)."""
    service = PipelineRunService()
    stdout = """
generated_tests/pkg/test_01.py::test_01_login PASSED [50%]
generated_tests/pkg/test_02.py::test_02_products PASSED [100%]
============================== 2 passed in 1.20s ==============================
"""
    captured: dict[str, object] = {}

    def fake_learn(self: object, evidence_dir: object) -> dict[str, int]:  # noqa: ARG002
        captured["evidence_dir"] = evidence_dir
        return {"sidecars": 2, "inserted": 1, "exists": 0, "errors": 0}

    with (
        patch("src.pipeline_run_service.subprocess.run") as mock_run,
        patch("src.pipeline_run_service.persist_run_result") as mock_persist,
        patch("src.flow_memory.FlowMemoryStore.learn_suite_flows", fake_learn),
    ):
        mock_run.return_value = CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")
        service.run_saved_test("generated_tests/pkg/test_01.py", cwd=".", persist=True)

    mock_persist.assert_called_once()
    # the chain hook gets the package's evidence dir
    assert captured["evidence_dir"] == Path("generated_tests/pkg/evidence").absolute()


def test_run_saved_test_directory_target_chains_package_own_evidence(tmp_path: Path) -> None:
    """A directory saved_path must chain the package's OWN evidence dir.

    Before the fix, package_dir was derived from ``Path(saved_path).parent`` —
    for a directory target that lands in ``generated_tests/evidence/`` and
    chains stale sidecars into flow memory. The UI/CLI always pass test files
    (where ``.parent`` is correct); only the learning-loop E2E passes a
    directory, and it had to park the legacy dir to work around this.
    """
    service = PipelineRunService()
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    stdout = "============================== 1 passed in 1.00s ==============================\n"
    captured: dict[str, object] = {}

    def fake_learn(self: object, evidence_dir: object) -> dict[str, int]:  # noqa: ARG002
        captured["evidence_dir"] = evidence_dir
        return {"sidecars": 0, "inserted": 0, "exists": 0, "errors": 0}

    with (
        patch("src.pipeline_run_service.subprocess.run") as mock_run,
        patch("src.pipeline_run_service.persist_run_result"),
        patch("src.flow_memory.FlowMemoryStore.learn_suite_flows", fake_learn),
    ):
        mock_run.return_value = CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")
        service.run_saved_test(str(pkg), cwd=".", persist=True)

    # the chain hook gets <pkg>/evidence — NOT <tmp>/evidence (the .parent bug)
    assert captured["evidence_dir"] == (pkg / "evidence").absolute()


def test_run_saved_test_file_target_still_chains_package_own_evidence() -> None:
    """A file saved_path must still chain its containing package's evidence dir
    (guards the UI/CLI path against the directory fix regressing files)."""
    service = PipelineRunService()
    pkg = Path("generated_tests/pkg")
    stdout = "============================== 1 passed in 1.00s ==============================\n"
    captured: dict[str, object] = {}

    def fake_learn(self: object, evidence_dir: object) -> dict[str, int]:  # noqa: ARG002
        captured["evidence_dir"] = evidence_dir
        return {"sidecars": 0, "inserted": 0, "exists": 0, "errors": 0}

    with (
        patch("src.pipeline_run_service.subprocess.run") as mock_run,
        patch("src.pipeline_run_service.persist_run_result"),
        patch("src.flow_memory.FlowMemoryStore.learn_suite_flows", fake_learn),
    ):
        mock_run.return_value = CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")
        service.run_saved_test(str(pkg / "test_01.py"), cwd=".", persist=True)

    assert captured["evidence_dir"] == (pkg / "evidence").absolute()


def test_run_saved_test_does_not_chain_on_preview_runs() -> None:
    """Non-persisting (preview) runs skip the suite-chain hook."""
    service = PipelineRunService()
    stdout = "\n============================== 1 passed in 1.00s ==============================\n"

    with (
        patch("src.pipeline_run_service.subprocess.run") as mock_run,
        patch("src.flow_memory.FlowMemoryStore.learn_suite_flows") as mock_learn,
    ):
        mock_run.return_value = CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")
        service.run_saved_test("generated_tests/test_demo.py", cwd=".", persist=False)

    mock_learn.assert_not_called()


# ---------------------------------------------------------------------------
# Suite-scaled pytest timeout
# ---------------------------------------------------------------------------


def _write_package(tmp_path: Path, tests_per_file: int, files: int = 1) -> Path:
    for i in range(files):
        body = "\n".join(f"def test_{i}_{j}():\n    assert True" for j in range(tests_per_file))
        (tmp_path / f"test_mod_{i}.py").write_text(body, encoding="utf-8")
    return tmp_path


def test_count_generated_tests_single_file(tmp_path: Path) -> None:
    pkg = _write_package(tmp_path, tests_per_file=3)
    assert count_generated_tests(pkg / "test_mod_0.py") == 3


def test_count_generated_tests_package_directory(tmp_path: Path) -> None:
    pkg = _write_package(tmp_path, tests_per_file=4, files=3)
    assert count_generated_tests(pkg) == 12


def test_count_generated_tests_missing_path_is_zero(tmp_path: Path) -> None:
    assert count_generated_tests(tmp_path / "nope.py") == 0


def test_timeout_has_a_floor_for_small_suites(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIPELINE_TEST_TIMEOUT", raising=False)
    pkg = _write_package(tmp_path, tests_per_file=2)
    assert resolve_test_timeout(pkg) == 600


def test_timeout_scales_with_a_large_suite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A flat 600s ceiling killed a healthy 48-test suite whose per-step evidence
    capture alone runs to ~10 minutes."""
    monkeypatch.delenv("PIPELINE_TEST_TIMEOUT", raising=False)
    pkg = _write_package(tmp_path, tests_per_file=48)
    assert resolve_test_timeout(pkg) == 1200


def test_timeout_env_override_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PIPELINE_TEST_TIMEOUT", "900")
    pkg = _write_package(tmp_path, tests_per_file=48)
    assert resolve_test_timeout(pkg) == 900
