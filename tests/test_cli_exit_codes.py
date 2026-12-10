"""d-0217: a refused command must not exit 0.

A refusal used to print ERROR and leave the process status at 0, because each
entry point's ``__main__`` threw away what ``main()`` returned. A script or a CI
step was told the command had worked. These tests pin a non-zero status for at
least one refusal on every entry point that can refuse - and that a success still
returns 0.

Entry points covered:

- ``scripts/rag_ingest.py`` (``--load`` refused, ``--dump`` refused);
- ``src/cli/main.py`` - ``tancat licence``, ``tancat config``, ``tancat update``;
- ``cli/evidence_cli.py`` - ``detail`` with nothing to show, and ``--rerun``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import rag_ingest
from src.licensing.window import WindowDecision

# ---------------------------------------------------------------------------
# scripts/rag_ingest.py
# ---------------------------------------------------------------------------


def test_rag_ingest_a_refusal_maps_to_one() -> None:
    assert rag_ingest.exit_code({"error": "The store already holds 3 row(s)"}) == 1


def test_rag_ingest_a_success_maps_to_zero() -> None:
    assert rag_ingest.exit_code({"dumped": 3}) == 0
    assert rag_ingest.exit_code({"golden": 0, "docs": 0, "pdfs": 0}) == 0


def test_rag_ingest_a_refused_load_returns_an_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from src.rag_store import StoreNotEmptyError

    backend = SimpleNamespace()
    backend.load = lambda path: (_ for _ in ()).throw(StoreNotEmptyError("The store already holds 3 row(s)."))
    monkeypatch.setattr(rag_ingest, "_export_backend", lambda: backend)

    result = rag_ingest.main(["--load", str(tmp_path / "store.ndjson")])

    assert result.get("error")
    assert rag_ingest.exit_code(result) == 1


def test_rag_ingest_a_refused_dump_returns_an_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from src.rag_export import ExportFormatError

    backend = SimpleNamespace()
    backend.dump = lambda path: (_ for _ in ()).throw(ExportFormatError("the dump would have been incomplete"))
    monkeypatch.setattr(rag_ingest, "_export_backend", lambda: backend)

    result = rag_ingest.main(["--dump", str(tmp_path / "store.ndjson")])

    assert "incomplete" in str(result["error"])
    assert rag_ingest.exit_code(result) == 1


@pytest.mark.subprocess
def test_rag_ingest_process_exits_non_zero_on_a_refused_load(tmp_path: Path) -> None:
    """The process status, not the return value: this is what d-0217 was about."""
    env = {
        **os.environ,
        "AITEST_STORAGE_ROOT": str(tmp_path),
        "AITEST_WORKSPACE": "exit-codes",
    }
    completed = subprocess.run(
        [sys.executable, "scripts/rag_ingest.py", "--load", str(tmp_path / "missing.ndjson")],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )

    assert completed.returncode == 1, completed.stdout + completed.stderr
    # Our own line is the one-sentence refusal; milvus-lite prints its own
    # "Method not implemented!" shutdown traceback to stderr, so the absence of the
    # word "Traceback" is not the thing to assert here.
    assert "ERROR: Could not read the export file" in completed.stderr


# ---------------------------------------------------------------------------
# src/cli/main.py - licence, config, update already returned codes; pin them
# ---------------------------------------------------------------------------


def test_licence_activate_without_a_key_is_refused() -> None:
    from src.cli.main import main

    assert main(["licence", "activate"]) == 2


def test_licence_with_an_unknown_action_is_refused() -> None:
    from src.cli.main import main

    assert main(["licence", "frobnicate"]) == 2


def test_config_with_an_impossible_value_is_refused() -> None:
    from src.cli.main import main

    assert main(["config", "set", "update_check", "perhaps"]) == 2


def test_update_refusal_returns_three(monkeypatch: pytest.MonkeyPatch) -> None:
    """A licence whose window has closed refuses the upgrade with exit 3."""
    import src.licensing.entitlement as entitlement
    from src.cli.main import main

    monkeypatch.setattr(
        entitlement,
        "upgrade_check",
        lambda **kwargs: WindowDecision(False, "Your update window ended on 2025-01-01.", None),
    )

    assert main(["update"]) == 3


def test_a_successful_licence_and_config_command_still_returns_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from src.cli.main import main

    assert main(["config", "get", "update_check"]) == 0
    capsys.readouterr()


# ---------------------------------------------------------------------------
# cli/evidence_cli.py
# ---------------------------------------------------------------------------


def _detail_main(monkeypatch: pytest.MonkeyPatch, last: list[dict[str, Any]], number: int = 1) -> int:
    import cli.evidence_cli as cli

    monkeypatch.setattr(cli, "_load_last_results", lambda: last)
    return cli.main(["detail", str(number)])


def test_evidence_detail_with_no_previous_search_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _detail_main(monkeypatch, []) == 1
    assert "No previous search results" in capsys.readouterr().err


def test_evidence_detail_with_a_result_number_out_of_range_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    last = [{"sidecar_path": "a.json", "test_name": "t", "test_package": "pkg"}]
    assert _detail_main(monkeypatch, last, number=9) == 1
    assert "not found" in capsys.readouterr().err


def test_evidence_detail_with_an_unreadable_sidecar_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import cli.evidence_cli as cli

    class _Missing:
        def get_sidecar_detail(self, path: str) -> None:
            return None

    last = [{"sidecar_path": "a.json", "test_name": "t", "test_package": "pkg"}]
    monkeypatch.setattr(cli, "_load_last_results", lambda: last)
    monkeypatch.setattr(cli, "_build_index", lambda: _Missing())

    assert cli.main(["detail", "1"]) == 1
    assert "Could not load sidecar" in capsys.readouterr().err


def test_evidence_search_with_no_matches_is_not_a_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An empty search result is a successful query, not a refusal."""
    import cli.evidence_cli as cli

    class _Empty:
        def search(self, **kwargs: Any) -> list[Any]:
            return []

    monkeypatch.setattr(cli, "_build_index", lambda: _Empty())

    assert cli.main(["search", "--query", "nothing"]) == 0
    capsys.readouterr()


def test_evidence_rerun_returns_what_pytest_returned(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import cli.evidence_cli as cli

    monkeypatch.setattr(cli, "subprocess", SimpleNamespace(run=lambda cmd: SimpleNamespace(returncode=3)))
    monkeypatch.setattr(cli, "_load_last_results", lambda: [])
    results = [SimpleNamespace(test_package="pkg", test_name="t", sidecar_path="a.json")]
    package_dir = tmp_path / "generated_tests" / "pkg"
    package_dir.mkdir(parents=True)
    (package_dir / "test_x.py").write_text("", encoding="utf-8")

    from src import storage

    monkeypatch.setattr(
        storage, "get_storage", lambda: SimpleNamespace(generated_tests_dir=lambda: tmp_path / "generated_tests")
    )

    assert cli._rerun_tests(results) == 3


def test_evidence_rerun_that_cannot_start_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import cli.evidence_cli as cli

    def _boom(cmd: list[str]) -> Any:
        raise OSError("pytest is not installed")

    monkeypatch.setattr(cli, "subprocess", SimpleNamespace(run=_boom))
    results = [SimpleNamespace(test_package="pkg", test_name="t", sidecar_path="a.json")]
    package_dir = tmp_path / "generated_tests" / "pkg"
    package_dir.mkdir(parents=True)
    (package_dir / "test_x.py").write_text("", encoding="utf-8")

    from src import storage

    monkeypatch.setattr(
        storage, "get_storage", lambda: SimpleNamespace(generated_tests_dir=lambda: tmp_path / "generated_tests")
    )

    assert cli._rerun_tests(results) == 1


@pytest.mark.subprocess
def test_evidence_cli_process_exits_non_zero_when_it_has_nothing_to_show(tmp_path: Path) -> None:
    env = {
        **os.environ,
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "TMPDIR": str(tmp_path),
    }
    completed = subprocess.run(
        [sys.executable, "-m", "cli.evidence_cli", "detail", "1"],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )

    assert completed.returncode != 0, completed.stdout + completed.stderr
    assert "No previous search results" in completed.stderr
