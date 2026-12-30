"""j-0306: the update check - one question a day, silent, and switchable off.

Every call is stubbed: no test touches the network or the real settings store.
"""

from __future__ import annotations

import json
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from src import version_check as V
from src.cli import main as cli_main


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A temp cache, a fresh setting, and a known current version."""
    cache = tmp_path / "update_check.json"
    monkeypatch.setattr(V, "cache_path", lambda: cache)
    monkeypatch.setattr(V, "current_version", lambda: "1.4.2")
    monkeypatch.setattr(V, "enabled", lambda: True)
    # The host may have TanCat-Setup.exe installed; keep the marker out of this tmp root so
    # the default channel here is the source/uv one (new tests choose the installer channel).
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "no-installer"))
    return cache


def _fetching(latest: str | None) -> Any:
    calls: list[str] = []

    def fetch(url: str, timeout: float = V.TIMEOUT_S) -> str | None:
        calls.append(url)
        return latest

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)


def test_a_fresh_cache_makes_no_call(_isolated: Path) -> None:
    V.write_cache({"last_checked_at": (NOW - timedelta(hours=1)).isoformat(), "latest_version": "1.5.0"}, _isolated)
    fetch = _fetching("1.5.0")

    result = V.check(now=NOW, fetcher=fetch)

    assert fetch.calls == []  # type: ignore[attr-defined]
    assert result.source == "cache"
    assert result.latest == "1.5.0"
    assert result.newer is True


def test_a_stale_cache_makes_exactly_one_call(_isolated: Path) -> None:
    V.write_cache({"last_checked_at": (NOW - timedelta(hours=25)).isoformat(), "latest_version": "1.4.2"}, _isolated)
    fetch = _fetching("1.5.0")

    result = V.check(now=NOW, fetcher=fetch)

    assert fetch.calls == [V.FEED_URL]  # type: ignore[attr-defined]
    assert result.source == "network"
    assert result.latest == "1.5.0"
    stored = V.read_cache(_isolated)
    assert stored["latest_version"] == "1.5.0"
    assert stored["last_checked_at"].startswith(NOW.date().isoformat())


def test_the_setting_off_means_no_call_at_all(_isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(V, "enabled", lambda: False)
    fetch = _fetching("1.5.0")

    assert V.check(force=True, now=NOW, fetcher=fetch).source == "off"
    assert V.notice(now=NOW) == ""
    V.refresh_in_background()
    assert fetch.calls == []  # type: ignore[attr-defined]


@pytest.mark.parametrize("failure", ["offline", "500", "parse", "timeout"])
def test_every_failure_is_silent(_isolated: Path, failure: str) -> None:
    def fetch(url: str, timeout: float = V.TIMEOUT_S) -> str | None:
        return None  # the module's own fetch maps every one of these failures to None

    result = V.check(now=NOW, fetcher=fetch)

    assert result.source == "error"
    assert result.latest is None
    assert V.notice(now=NOW) == ""
    assert V.read_cache(_isolated).get("last_checked_at"), "a failed check must still count as today's check"


def test_the_notice_appears_only_when_the_remote_version_is_newer(_isolated: Path) -> None:
    V.write_cache({"last_checked_at": NOW.isoformat(), "latest_version": "1.5.0"}, _isolated)
    assert V.notice(now=NOW) == "TanCat 1.5.0 is available; you have 1.4.2. Run: tancat update"

    V.write_cache({"last_checked_at": NOW.isoformat(), "latest_version": "1.4.2"}, _isolated)
    assert V.notice(now=NOW) == ""

    V.write_cache({"last_checked_at": NOW.isoformat()}, _isolated)
    assert V.notice(now=NOW) == "", "no known version must never produce a notice"


def test_the_notice_is_shown_once_per_version_per_day(_isolated: Path) -> None:
    V.write_cache({"last_checked_at": NOW.isoformat(), "latest_version": "1.5.0"}, _isolated)

    assert V.notice(now=NOW) != ""
    assert V.notice(now=NOW + timedelta(hours=2)) == "", "the same line repeated inside the day"
    assert V.notice(now=NOW + timedelta(days=1, hours=1)) != "", "a new day shows it again"

    V.write_cache({"last_checked_at": NOW.isoformat(), "latest_version": "1.6.0"}, _isolated)
    assert V.notice(now=NOW + timedelta(hours=3)) != "", "a NEW version is announced at once"


def test_the_manual_check_bypasses_the_cache(_isolated: Path) -> None:
    V.write_cache({"last_checked_at": NOW.isoformat(), "latest_version": "1.4.2"}, _isolated)
    fetch = _fetching("1.5.0")

    result = V.check(force=True, now=NOW, fetcher=fetch)

    assert fetch.calls == [V.FEED_URL]  # type: ignore[attr-defined]
    assert result.latest == "1.5.0"


def test_version_comparison_ignores_suffixes() -> None:
    assert V.is_newer("1.5.0", "1.4.2")
    assert not V.is_newer("1.4.2", "1.4.2")
    assert not V.is_newer("1.4.1", "1.4.2")
    assert V.is_newer("2.0.0rc1", "1.9.9")


def test_the_manual_cli_check_prints_plainly(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(V, "_fetch", lambda url, timeout=V.TIMEOUT_S: "1.5.0")

    assert cli_main.main(["update", "--check"]) == 0
    out = capsys.readouterr().out
    assert "TanCat 1.5.0 is available" in out
    assert "tancat update" in out


def _activation(created: date) -> Any:
    """A stored licence, as the update gate reads it."""
    from src.licensing.activation import Activation

    return Activation(
        key="00000-00000-00000-00000-00000",
        instance_id="lki_test",
        instance_name="test",
        status="active",
        created_at=f"{created.isoformat()}T00:00:00+00:00",
        last_checked=f"{created.isoformat()}T00:00:00+00:00",
    )


def _valid() -> Any:
    """The relay's answer at update time: still active."""
    from src.licensing.activation import ValidationResult

    return ValidationResult("ok", "ok", "")


def test_the_upgrade_refuses_past_the_window_with_the_version_that_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from datetime import date

    from src.licensing import entitlement

    state = entitlement.LicenceState(
        "activated",
        "pro",
        date(2025, 1, 1),
        activation=_activation(date(2024, 1, 1)),
    )
    monkeypatch.setattr(entitlement, "resolve", lambda: state)
    # The store says the key is fine; the window is what refuses here.
    monkeypatch.setattr(entitlement.store, "validate", lambda: _valid())

    assert cli_main.main(["update"]) == 3
    err = capsys.readouterr().err
    # The version named is the one actually installed (the fixture pins 1.4.2).
    assert "Version 1.4.2 keeps working" in err
    assert "2025-01-01" in err


def test_the_upgrade_inside_the_window_prints_the_command_and_does_not_shell_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from datetime import date

    from src.licensing import entitlement

    state = entitlement.LicenceState(
        "activated",
        "pro",
        date(2099, 1, 1),
        activation=_activation(date(2098, 1, 1)),
    )
    monkeypatch.setattr(entitlement, "resolve", lambda: state)
    monkeypatch.setattr(entitlement.store, "validate", lambda: _valid())

    assert cli_main.main(["update"]) == 0
    out = capsys.readouterr().out
    assert "uv tool upgrade tancat" in out
    assert "pip install" not in out


# -- j-0306 follow-up: an unowned feed is an attack surface ------------------


def _feed(**info_overrides: object) -> dict[str, Any]:
    info: dict[str, Any] = {
        "name": "tancat",
        "version": "1.5.0",
        "home_page": "https://tancat.dev",
        "project_urls": {"Repository": "https://github.com/tancat-ai/tancat"},
        "author": "Louis Cattano",
    }
    info.update(info_overrides)
    return {"info": info}


class _Response:
    """A urlopen() response that carries a fixed JSON body."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def _stub_urlopen(payload: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request: Any, timeout: float = 0.0) -> _Response:
        return _Response(payload)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)


def test_a_feed_with_our_identity_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_urlopen(_feed(), monkeypatch)

    assert V._fetch(V.FEED_URL) == "1.5.0"


def test_a_feed_whose_author_and_urls_are_not_ours_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """The supply-chain case: someone else registered the name first."""
    squatter = _feed(
        home_page="https://example.com/tancat",
        project_urls={"Homepage": "https://example.com"},
        author="Somebody Else",
    )
    _stub_urlopen(squatter, monkeypatch)

    assert V._fetch(V.FEED_URL) is None, "a feed that is not ours was trusted"


def test_identity_matches_requires_the_exact_name_and_a_real_hostname() -> None:
    assert V.identity_matches(_feed())
    assert not V.identity_matches(_feed(name="tancat-pro"))
    assert not V.identity_matches(_feed(name="tancat", home_page="", project_urls={}, author="Anon"))

    # A repository URL is enough on its own.
    assert V.identity_matches(_feed(home_page="", project_urls={"Source": "https://github.com/tancat-ai/tancat"}))
    # A subdomain of our site is ours.
    assert V.identity_matches(_feed(home_page="https://www.tancat.dev", project_urls={}))
    # An author field is NOT a URL and no longer counts on its own.
    assert not V.identity_matches(_feed(home_page="", project_urls={}, author="hello@tancat.dev"))
    # An empty or malformed payload is no answer.
    assert not V.identity_matches({})
    assert not V.identity_matches({"info": "nope"})


@pytest.mark.parametrize(
    "url",
    [
        "https://tancat.dev.evil.com",  # our domain as a prefix of someone else's host
        "https://evil.com/tancat.dev",  # our domain in the path
        "https://evil.com/?next=tancat.dev",  # our domain in a query string
        "https://github.com.evil.com/tancat-ai/tancat",  # the repo spoofed the same way
        "https://evil.com/github.com/tancat-ai/tancat",
    ],
)
def test_a_spoofed_hostname_is_refused(url: str) -> None:
    """Parsed, not substring-matched: text that contains our domain proves nothing."""
    assert not V.identity_matches(_feed(home_page=url, project_urls={})), url
    assert not V.identity_matches(_feed(home_page="", project_urls={"Homepage": url})), url


# -- the packaging metadata must satisfy the identity gate --------------------


def test_the_real_pyproject_publishes_the_identity_the_check_requires() -> None:
    """The point of the marker: our first release must satisfy our own gate.

    If the published metadata lacks these, every customer's check silently sees
    "no answer" - the worst failure mode, because nobody would notice.
    """
    import tomllib

    root = Path(__file__).resolve().parent.parent
    with (root / "pyproject.toml").open("rb") as handle:
        project = tomllib.load(handle)["project"]

    # PEP 621 puts these in the [project.urls] table (a flat `project_urls` key
    # inside [project] is dropped by the packager - j-0313 review).
    urls = project.get("urls") or {}
    assert urls.get("Repository") == "https://github.com/tancat-ai/tancat"
    assert urls.get("Homepage") == "https://tancat.dev"

    assert V._is_our_hostname(urls["Repository"]), "the repository URL is not recognised as ours"
    assert V._is_our_hostname(urls["Homepage"]), "the homepage URL is not recognised as ours"

    # And the whole thing passes the gate as published.
    feed = {
        "info": {
            "name": project["name"],
            "version": project["version"],
            "author_email": project["authors"][0]["email"],
            "project_urls": dict(urls),
        }
    }
    assert V.identity_matches(feed), "our own published metadata would fail our own check"


# -- j-0306 review: two branches nothing covered -----------------------------


def test_the_manual_check_with_the_setting_off_makes_no_call(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Off means off, even for the command a person typed themselves."""
    monkeypatch.setattr(V, "enabled", lambda: False)
    calls: list[str] = []

    def fetch(url: str, timeout: float = V.TIMEOUT_S) -> str | None:
        calls.append(url)
        return "1.5.0"

    monkeypatch.setattr(V, "_fetch", fetch)

    assert cli_main.main(["update", "--check"]) == 0
    out = capsys.readouterr().out
    assert "update check is off" in out
    assert "1.5.0" not in out
    assert calls == []


def test_the_background_refresh_returns_before_the_fetch_completes(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No command may wait on the network, so the refresh must not block."""
    import threading
    import time

    started = threading.Event()
    release = threading.Event()

    def slow_fetch(url: str, timeout: float = V.TIMEOUT_S) -> str | None:
        started.set()
        release.wait(timeout=5)
        return "1.5.0"

    monkeypatch.setattr(V, "_fetch", slow_fetch)

    began = time.monotonic()
    V.refresh_in_background(_isolated)
    elapsed = time.monotonic() - began

    assert elapsed < 1.0, f"refresh_in_background blocked for {elapsed:.2f}s"
    assert started.wait(timeout=2), "the background check never started"
    release.set()

    for _ in range(50):
        if V.read_cache(_isolated).get("latest_version"):
            break
        time.sleep(0.05)
    assert V.read_cache(_isolated).get("latest_version") == "1.5.0", "the background result was not recorded"


# -- j-0313 review: one version, and the same one from a source run -----------


def test_a_source_run_reports_the_version_the_wheel_carries(tmp_path: Path) -> None:
    """The fallback used to be a hardcoded 0.1.0, so a source checkout reported
    a newer release as available against its own tree.

    A developer machine may hold an OLD wheel (say 1.0.0) while the tree says 0.1.0.
    Installed metadata wins, so that machine fails this assertion for a reason that
    is not a regression. The check skips with both numbers named instead of turning
    red - a stale local install must not look like a product bug (t-1505). The wheel
    half below still runs, and CI (a clean environment) always measures the fallback.
    """
    import subprocess
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as installed_metadata_version

    from src.version_info import installed_version, pyproject_version

    root = Path(__file__).resolve().parent.parent
    source_version = pyproject_version(root)
    assert source_version, "pyproject.toml has no [project].version"

    try:
        wheel_version = installed_metadata_version("tancat")
    except PackageNotFoundError:
        wheel_version = None
    if wheel_version is not None and wheel_version != source_version:
        pytest.skip(
            f"this machine has tancat {wheel_version} installed while pyproject.toml says "
            f"{source_version} - a stale local install, not a regression. "
            "Reinstall the tree (uv sync --reinstall) to run this check."
        )

    # A source run reads the same number (installed metadata, else pyproject).
    assert installed_version() == source_version

    # And so does the built wheel's metadata, read from the artefact. A fresh directory
    # each run: the old fixed path kept a previous version's wheel, and `next(glob)`
    # picked it (t-1533: pyproject moved to 0.1.1, the stale wheel still said 0.1.0).
    out = tmp_path / "dist"
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(out)], cwd=root, check=True, capture_output=True)
    wheel = next(out.glob("*.whl"))
    import zipfile

    with zipfile.ZipFile(wheel) as archive:
        metadata = next(n for n in archive.namelist() if n.endswith("METADATA"))
        version_line = next(
            line for line in archive.read(metadata).decode().splitlines() if line.startswith("Version: ")
        )
    assert version_line == f"Version: {source_version}", f"{version_line} vs {source_version}"


def test_an_unknown_current_version_never_looks_outdated() -> None:
    """No metadata and no pyproject means 'unknown', not 'older'."""
    from src import version_check as V

    assert not V.is_newer("1.0.0", "unknown")
    assert not V.is_newer("unknown", "1.0.0")


# ---------------------------------------------------------------------------
# t-1521: the switch has three routes - saved setting, CLI, environment
# ---------------------------------------------------------------------------


def test_the_environment_turns_the_check_off_and_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from src import version_check

    monkeypatch.setenv(version_check.UPDATE_CHECK_ENV, "0")
    assert version_check.env_override() is False
    monkeypatch.setenv(version_check.UPDATE_CHECK_ENV, "off")
    assert version_check.env_override() is False
    monkeypatch.setenv(version_check.UPDATE_CHECK_ENV, "1")
    assert version_check.env_override() is True
    monkeypatch.setenv(version_check.UPDATE_CHECK_ENV, "perhaps")
    # A typo is ignored, not taken as "off".
    assert version_check.env_override() is None
    monkeypatch.delenv(version_check.UPDATE_CHECK_ENV)
    assert version_check.env_override() is None


def test_the_cli_sets_the_same_switch_the_ui_uses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from src import settings_store, version_check
    from src.cli import main as cli_main

    saved: dict[str, object] = {}
    monkeypatch.setattr(settings_store, "save_setting", lambda key, value: saved.__setitem__(key, value))
    monkeypatch.setattr(settings_store, "load_setting", lambda key, default=None: saved.get(key, default))
    # This file isolates the switch; make the effective value follow the saved one.
    monkeypatch.setattr(version_check, "enabled", lambda: bool(saved.get(version_check.UPDATE_CHECK_SETTING, True)))

    assert cli_main.main(["config", "set", "update_check", "off"]) == 0
    assert saved == {version_check.UPDATE_CHECK_SETTING: False}
    capsys.readouterr()

    assert cli_main.main(["config", "get", "update_check"]) == 0
    assert "effective: off" in capsys.readouterr().out

    assert cli_main.main(["config", "set", "update_check", "sideways"]) == 2
    assert saved == {version_check.UPDATE_CHECK_SETTING: False}


# ---------------------------------------------------------------------------
# d-0358: installed Windows app updates through TanCat-Setup.exe, not pip/uv
# ---------------------------------------------------------------------------


def test_the_notice_for_a_windows_setup_install_points_to_the_new_setup(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(V, "installed_windows_app", lambda: True)
    V.write_cache({"last_checked_at": NOW.isoformat(), "latest_version": "1.5.0"}, _isolated)

    text = V.notice(now=NOW)

    assert "TanCat 1.5.0 is available; you have 1.4.2." in text
    assert V.INSTALLER_UPDATE_LINE in text
    assert "Download and run the new TanCat-Setup.exe from https://github.com/tancat-ai/tancat/releases/latest" in text
    assert "pip install" not in text
    assert "uv tool upgrade" not in text
    assert "Run: tancat update" not in text


def test_the_manual_check_for_a_windows_setup_install_prints_the_download(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(V, "installed_windows_app", lambda: True)
    monkeypatch.setattr(V, "_fetch", lambda url, timeout=V.TIMEOUT_S: "1.5.0")

    assert cli_main.main(["update", "--check"]) == 0
    out = capsys.readouterr().out
    assert "TanCat 1.5.0 is available; you have 1.4.2." in out
    assert V.INSTALLER_UPDATE_LINE in out
    assert V.RELEASES_URL in out
    assert "TanCat-Setup.exe" in out
    assert "pip install" not in out
    assert "uv tool upgrade" not in out


def test_the_upgrade_for_a_windows_setup_install_prints_the_download_not_pip(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from datetime import date

    from src.licensing import entitlement

    state = entitlement.LicenceState(
        "activated",
        "pro",
        date(2099, 1, 1),
        activation=_activation(date(2098, 1, 1)),
    )
    monkeypatch.setattr(entitlement, "resolve", lambda: state)
    monkeypatch.setattr(entitlement.store, "validate", lambda: _valid())
    monkeypatch.setattr(V, "installed_windows_app", lambda: True)

    assert cli_main.main(["update"]) == 0
    out = capsys.readouterr().out
    assert "You have TanCat" in out
    assert V.INSTALLER_UPDATE_LINE in out
    assert "TanCat-Setup.exe" in out
    assert V.RELEASES_URL in out
    assert "pip install" not in out
    assert "uv tool upgrade" not in out
    assert "tancat --version" not in out


def test_installed_windows_app_reads_the_installer_launcher_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "Programs" / "TanCat" / "TanCat.cmd"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(V.os, "name", "posix")
    assert not V.installed_windows_app(), "non-Windows is never the installed Windows app"
    monkeypatch.setattr(V.os, "name", "nt")
    assert not V.installed_windows_app(), "missing installer launcher must not claim an install"
    marker.parent.mkdir(parents=True)
    marker.write_text("@echo off\n", encoding="utf-8")
    assert V.installed_windows_app(), "TanCat-Setup.exe's launcher marks the installed app"
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert not V.installed_windows_app()


def test_installed_windows_app_does_not_build_a_path_under_a_faked_nt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Faking os.name='nt' on Linux must not instantiate pathlib's WindowsPath.

    The marker check reads LOCALAPPDATA and uses os.path, so it works on both
    platforms when a test simulates Windows by faking os.name.
    """
    marker = tmp_path / "Programs" / "TanCat" / "TanCat.cmd"
    marker.parent.mkdir(parents=True)
    marker.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(V.os, "name", "nt")

    def _no_path(*args: object, **kwargs: object) -> object:
        raise AssertionError("installed_windows_app must not construct pathlib.Path under a faked nt")

    monkeypatch.setattr(V, "Path", _no_path)
    assert V.installed_windows_app()
