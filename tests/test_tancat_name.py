"""j-0411: the product's own name, in the folder and in the settings it reads.

Two contracts, and both are about a buyer's data rather than a label:

1. **The data folder** is ``%LOCALAPPDATA%\\TanCat`` (the folder the installer already writes its
   logs into), and a machine that ran an earlier build has its folder moved into it **once**, with
   the licence intact. The migration test plants a *signed* licence in the old folder, moves it, and
   reads the same licence id, tier and window back from the new one - the check that says a rename
   did not cost a buyer their purchase.

2. **The four documented settings** are ``TANCAT_*``, and the old ``AITEST_*`` names no longer do
   anything. No fallback, by the owner's decision: a variable that silently still works is a second
   name, and the point is that there is one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from src import secure_config
from src.licensing import activation, entitlement
from src.licensing.license import license_status
from tests.licence_signing import signed_cache


def test_the_data_folder_is_the_app_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))
    assert secure_config.data_dir() == tmp_path / "AppData" / "Local" / "TanCat"


def test_off_windows_it_follows_the_xdg_location(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    assert secure_config.data_dir() == tmp_path / "share" / "TanCat"


class TestTheMigrationFromTheOldFolder:
    """A buyer who activated a licence before the rename keeps it."""

    def _plant(self, home: Path) -> dict[str, Any]:
        legacy = secure_config.legacy_dir()  # tests/conftest.py points this at a temp folder
        legacy.mkdir(parents=True, exist_ok=True)
        record = signed_cache()  # a signed cache, the shape a paying buyer has on disk
        (legacy / "licence.json").write_text(json.dumps(record), encoding="utf-8")
        (legacy / "settings.enc").write_bytes(b"encrypted settings")
        (legacy / "config.key").write_bytes(b"k" * 32)
        (legacy / "last_run.json").write_text('{"version": "0.1.2"}', encoding="utf-8")
        return record

    def test_the_licence_comes_across_and_still_reads_pro(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = Path.home()
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))  # its own data folder
        monkeypatch.delenv("TANCAT_LICENCE_FILE", raising=False)
        record = self._plant(home)

        assert secure_config.migrate_on_start() is True

        new = secure_config.data_dir()
        assert (new / "licence.json").is_file(), "the licence did not move"
        assert not secure_config.legacy_dir().exists(), "the old folder must be gone, not left behind"

        status = license_status()
        stored = activation.load()[0]
        assert stored is not None
        assert stored.masked_key == record["key"][:5] + "-...-" + record["key"][-5:]
        assert status.status == "valid"
        assert status.tier == "pro", "a moved licence must not read as free"
        assert status.window_end == record["certificate_window_end"]

    def test_a_second_run_moves_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        home = Path.home()
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
        self._plant(home)
        secure_config.migrate_on_start()
        assert secure_config.migrate_on_start() is False, "the migration must be once, not every start"

    def test_a_file_the_new_folder_already_has_is_never_overwritten(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The installer's own folder wins: a stale old file must not replace a fresh one."""
        home = Path.home()
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
        new = secure_config.data_dir()
        new.mkdir(parents=True, exist_ok=True)
        (new / "app.pid").write_text("1234", encoding="utf-8")
        self._plant(home)
        (secure_config.legacy_dir() / "app.pid").write_text("9999", encoding="utf-8")

        secure_config.migrate_on_start()

        assert (new / "app.pid").read_text(encoding="utf-8") == "1234"
        assert (secure_config.legacy_dir() / "app.pid").is_file(), "the file it kept must stay where it was"


def test_reading_the_path_never_moves_the_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """j-0411: the move is a start-up action, so a script or a test that reads the path cannot
    take a buyer's licence folder with it. This is the leak that moved the owner's folder twice
    on 2026-12-13: every caller of `_config_dir()` ran the migration."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    legacy = secure_config.legacy_dir()
    legacy.mkdir(parents=True, exist_ok=True)
    (legacy / "licence.json").write_text("{}", encoding="utf-8")

    secure_config._config_dir()
    secure_config._config_path()
    secure_config.data_dir()

    assert (legacy / "licence.json").is_file(), "reading the path moved the buyer's folder"
    assert not (secure_config.data_dir() / "licence.json").exists()
    # The session-scoped legacy folder is shared; leave no planted licence for a later
    # test's startup migration to move into the suite's own data folder.
    for child in legacy.iterdir():
        child.unlink()
    legacy.rmdir()


def test_the_cli_entry_point_is_where_the_move_happens() -> None:
    """The two front ends call it, and they are the only callers in the product."""
    import subprocess

    root = Path(__file__).resolve().parent.parent
    hits = subprocess.run(
        ["git", "grep", "-l", "migrate_on_start", "--", "src", "cli"],
        cwd=root,
        capture_output=True,
        text=True,
    ).stdout.split()
    assert sorted(hits) == ["src/cli/main.py", "src/secure_config.py", "src/ui/streamlit_app.py"], hits


class TestTheFourDocumentedSettings:
    """TANCAT_* works; AITEST_* does nothing at all (no fallback)."""

    def test_the_licence_file_variable(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        target = tmp_path / "elsewhere" / "licence.json"
        monkeypatch.setenv("TANCAT_LICENCE_FILE", str(target))
        monkeypatch.setenv("AITEST_LICENCE_FILE", str(tmp_path / "old-name.json"))

        assert activation.default_path() == target
        assert entitlement.default_licence_path() == target

    def test_the_workspace_variable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The storage singleton takes its workspace from TANCAT_WORKSPACE, and only from it."""
        from src import storage

        monkeypatch.setenv("TANCAT_WORKSPACE", "new-name")
        monkeypatch.setenv("AITEST_WORKSPACE", "old-name")
        monkeypatch.delenv("AITEST_STORAGE_ROOT", raising=False)
        storage._storage = None

        assert storage.get_storage().workspace == "new-name"

        monkeypatch.delenv("TANCAT_WORKSPACE", raising=False)
        storage._storage = None
        assert storage.get_storage().workspace == "default", "the old name must resolve to nothing"
        storage._storage = None

    def test_the_rag_scope_variable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src import rag_learn

        monkeypatch.setenv("TANCAT_RAG_SCOPE", "new-scope")
        monkeypatch.setenv("AITEST_RAG_SCOPE", "old-scope")
        assert rag_learn.effective_site_identity("https://shop.example.com") == "scope:new-scope"

        monkeypatch.delenv("TANCAT_RAG_SCOPE", raising=False)
        assert rag_learn.effective_site_identity("https://shop.example.com") == "shop.example.com"

    def test_the_ui_port_variable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """`tancat ui` reads TANCAT_UI_PORT; the old name leaves the default port alone."""
        from src.cli import main as cli_main

        seen: list[list[str]] = []

        def _record(command: list[str]) -> int:
            seen.append(list(command))
            return 0

        monkeypatch.setattr(cli_main.subprocess, "call", _record)

        monkeypatch.setenv("TANCAT_UI_PORT", "8600")
        monkeypatch.setenv("AITEST_UI_PORT", "8700")
        assert cli_main.main(["ui"]) == 0
        assert "8600" in seen[-1], f"the port was not taken from TANCAT_UI_PORT: {seen[-1]}"

        monkeypatch.delenv("TANCAT_UI_PORT", raising=False)
        assert cli_main.main(["ui"]) == 0
        assert "8501" in seen[-1], f"the old name set a port: {seen[-1]}"

    def test_the_old_names_are_gone_from_the_source(self) -> None:
        """No fallback means no second name anywhere a buyer's CI could copy."""
        import subprocess

        root = Path(__file__).resolve().parent.parent
        found = subprocess.run(
            [
                "git",
                "grep",
                "-l",
                "-E",
                "AITEST_(WORKSPACE|RAG_SCOPE|LICENCE_FILE|UI_PORT)",
                "--",
                "src",
                "cli",
                "scripts",
                "tests",
                ".github",
                "docs",
                # This file is the one place allowed to name the old variables: the tests above
                # set them to prove they do nothing.
                ":!tests/test_tancat_name.py",
            ],
            cwd=root,
            capture_output=True,
            text=True,
        )
        assert found.stdout.strip() == "", f"the old names are still referenced: {found.stdout}"
