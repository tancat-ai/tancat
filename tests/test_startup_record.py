"""t-1721 (B2): a refusal must be actionable, so every start records its version.

``entitlement`` names the version that keeps working by reading this machine's
last-run record, and only the CLI ever wrote one. A buyer who used the Streamlit UI
only, or who installed the newer build fresh, was refused with "The version you
already have keeps working" - no version, no command, nothing to do.

Now: every front end records the version it is starting (one helper, called after the
licence gate allows it), and when nothing was ever recorded the refusal names the
releases page and the date the working versions stop at, which the message already
knows.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from src.licensing import entitlement
from src.licensing.entitlement import RELEASES_URL, refusal_message
from src.version_info import installed_version
from tests.apptest_support import APPTEST_TIMEOUT

LICENCE_TEXT = json.dumps(
    {
        "key": "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE",
        "instance_id": "lki_testinstance000000000000",
        "instance_name": "ci-runner",
        "status": "active",
        "created_at": "2026-06-01T00:00:00+00:00",
        "expires_at": "",
        "activation_limit": 1,
        "last_checked": "2026-06-01T00:00:00+00:00",
    }
)


@pytest.fixture
def licence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "licence.json"
    path.write_text(LICENCE_TEXT, encoding="utf-8")
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(path))
    monkeypatch.setattr(entitlement, "default_last_run_path", lambda: tmp_path / "last_run.json")
    return path


@pytest.fixture
def record(licence: Path) -> Path:
    return licence.parent / "last_run.json"


# ---------------------------------------------------------------------------
# The one helper both front ends call
# ---------------------------------------------------------------------------


def test_record_this_start_writes_the_version_when_a_licence_is_activated(licence: Path, record: Path) -> None:
    written = entitlement.record_this_start()

    assert written == installed_version()
    assert record.exists(), "the CLI and the UI must both leave this record"
    assert json.loads(record.read_text(encoding="utf-8"))["version"] == installed_version()


def test_record_this_start_writes_nothing_without_a_licence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: Path
) -> None:
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "absent.json"))

    assert entitlement.record_this_start() == ""
    assert not record.exists(), "a free install has nothing to remember"


def test_the_cli_records_the_start(licence: Path, record: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.cli import main as cli_main

    assert cli_main._startup_backstop() is None
    assert record.exists()
    assert json.loads(record.read_text(encoding="utf-8"))["version"] == installed_version()


def test_the_streamlit_app_records_the_start(licence: Path, record: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The UI path, which never recorded anything before t-1721."""
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("LLM_PROVIDER", "openai-local")  # no first-run probe
    app = str(Path(__file__).resolve().parent.parent / "streamlit_app.py")

    AppTest.from_file(app, default_timeout=APPTEST_TIMEOUT).run(timeout=APPTEST_TIMEOUT)

    assert record.exists(), "the UI left no last-run record, so a later refusal could name no version"
    assert json.loads(record.read_text(encoding="utf-8"))["version"] == installed_version()


# ---------------------------------------------------------------------------
# The refusal when nothing was ever recorded
# ---------------------------------------------------------------------------


def test_a_refusal_with_no_record_is_actionable() -> None:
    """No version to name, so it names the releases page and the date that works."""
    message = refusal_message(date(2026, 11, 29), date(2026, 12, 7), "")

    assert RELEASES_URL in message
    assert "reinstall the last version released before 2026-12-07" in message
    assert "release" in message.lower()
    assert "The version you already have keeps working" not in message, "that sentence gave no instruction"


def test_a_refusal_with_a_record_names_the_command() -> None:
    message = refusal_message(date(2026, 11, 29), date(2026, 12, 7), "0.1.2")

    assert "Version 0.1.2 keeps working" in message
    assert "pip install 'tancat==0.1.2'" in message


def test_held_version_sentence_without_a_window_still_says_where_to_look() -> None:
    sentence = entitlement.held_version_sentence("")

    assert RELEASES_URL in sentence
    assert "reinstall" in sentence.lower()


def test_the_ui_only_buyer_reads_the_actionable_sentence(licence: Path, record: Path) -> None:
    """End to end through the decision a refused UI start renders."""
    from src.licensing.license import license_status

    assert not record.exists()

    result = license_status(build_date=date(2027, 7, 1), today=date(2027, 7, 1))

    assert result.may_run is False
    assert RELEASES_URL in result.reason
    assert "reinstall the last version released before 2027-06-01" in result.reason


def test_a_refused_build_does_not_overwrite_the_record(licence: Path, record: Path) -> None:
    """The record must keep pointing at a version that works, so a refusal never writes it."""
    record.write_text(json.dumps({"version": "0.1.1"}), encoding="utf-8")
    from src.licensing import entitlement as ent

    class _Refused:
        allowed = False
        message = "refused"

    original = ent.startup_check
    ent.startup_check = lambda **kwargs: _Refused()  # type: ignore[assignment]
    try:
        from src.cli import main as cli_main

        # The CLI refuses before it records anything.
        cli_main._startup_backstop()
    finally:
        ent.startup_check = original

    assert json.loads(record.read_text(encoding="utf-8"))["version"] == "0.1.1"
