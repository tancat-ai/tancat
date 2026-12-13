"""j-0418: creating the data folder must never take the owner's access away (d-0276, d-0285).

The old `_restrict_to_owner` ran `icacls <path> /inheritance:r /grant:r "<USERNAME>:F" SYSTEM:F`
on Windows: it stripped inheritance FIRST, then granted to an environment variable that any
process can set. Under the test harness the grant did not apply while the strip already had, so
the folder and the files in it came out with an EMPTY DACL. Twice on 2026-12-13 the owner's
licence became unreadable that way, and the second time his product fell to Free Community.

These tests are the ones that were missing. The first three would all fail against the old code;
the fourth says the licence still works after the folder is made.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from src import secure_config
from src.licensing.license import license_status
from tests.licence_signing import signed_cache

WINDOWS = os.name == "nt"


def _temp_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data folder in a temporary home, the way a real one is created."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return secure_config._config_dir()


def test_a_folder_created_in_a_temp_home_is_readable_by_the_creator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The create must leave the owner able to read what goes in it."""
    folder = _temp_data(tmp_path, monkeypatch)
    licence = folder / "licence.json"
    licence.write_text('{"key": "x"}', encoding="utf-8")

    assert secure_config._is_readable(folder), "the folder the product created is not readable"
    assert licence.read_text(encoding="utf-8") == '{"key": "x"}', "the file written into it is not readable"


def test_a_hostile_username_cannot_remove_access(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The harness's USERNAME is not the owner's account; it must not be able to matter.

    Driven exactly as the harness drove it: an account name that icacls cannot resolve. Against
    the old code this leaves an empty DACL and the file unreadable; the fix makes USERNAME
    irrelevant, because no grant is made at all.
    """
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("USERNAME", "CodexSandboxUsers")
    folder = _temp_data(tmp_path, monkeypatch)
    licence = folder / "licence.json"
    licence.write_text('{"key": "y"}', encoding="utf-8")

    secure_config._restrict_to_owner(folder)
    secure_config._restrict_to_owner(licence)

    if WINDOWS:
        assert secure_config._is_readable(folder), "a bogus USERNAME left the folder unreadable"
        assert secure_config._is_readable(licence), "a bogus USERNAME left the file unreadable"
    else:
        assert licence.stat().st_mode & 0o777 == 0o600, "POSIX keeps the file owner-only"


def test_the_harness_never_changes_permissions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Under pytest the function returns before it touches anything - no icacls, no chmod."""
    folder = _temp_data(tmp_path, monkeypatch)
    calls: list[list[str]] = []

    def _record(cmd: list[str], *_args: object, **_kwargs: object) -> object:
        calls.append(list(cmd))
        raise AssertionError(f"the suite ran an ACL command: {cmd}")

    monkeypatch.setattr(secure_config.subprocess, "run", _record)
    changed: list[Path] = []
    monkeypatch.setattr(secure_config.os, "chmod", lambda path, mode: changed.append(Path(path)))

    assert os.environ.get("PYTEST_CURRENT_TEST"), "pytest must set PYTEST_CURRENT_TEST for this test to mean anything"
    secure_config._restrict_to_owner(folder)

    assert calls == [], f"the suite ran an ACL command: {calls}"
    assert changed == [], f"the suite changed a mode: {changed}"


def test_the_licence_reads_back_after_the_folder_is_created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole point: a licence in the folder the product just created still reads."""
    monkeypatch.delenv("TANCAT_LICENCE_FILE", raising=False)
    folder = _temp_data(tmp_path, monkeypatch)
    (folder / "licence.json").write_text(json.dumps(signed_cache()), encoding="utf-8")

    status = license_status()

    assert status.status == "valid"
    assert status.tier == "pro", "the licence in a freshly created folder did not read back"
    assert secure_config._is_readable(folder / "licence.json")
