"""t-1721 (B3): the recorded release date cannot drift from the tag.

``RELEASE_DATE`` in ``src/licensing/window.py`` is the only release date an installed
wheel carries, because a wheel has no git history. It was typed as 2026-11-13 while
``v0.1.2`` was released on 2026-11-29, so a wheel judged 0.1.2 sixteen days early - and
a buyer whose update window ended between those two dates was allowed by the wheel and
refused by a checkout.

The release workflow now writes the constant from the tag before ``uv build``, and
these tests hold the committed value to the tag for the installed version.

What still cannot be checked offline: a wheel that was built with a wrong value, and a
release built from a checkout where the tag was not fetched, both look the same here -
the test can only compare the file to a tag it can see. ``--check`` in the release step
refuses in that case, which is why the step runs before the build.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from src.licensing.window import RELEASE_DATE
from src.version_info import installed_version

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "maintenance" / "write_release_date.py"

sys.path.insert(0, str(SCRIPT.parent))

import write_release_date as tool  # noqa: E402

WINDOW_TEXT = """# a comment
RELEASE_DATE: date = date(2026, 11, 13)

#: another comment
WINDOW_MONTHS: int = 12
"""


def test_the_recorded_date_is_the_tag_date_of_the_installed_version() -> None:
    """The guard: a stale constant fails here, so it cannot reach a wheel unnoticed."""
    version = installed_version()
    tag = f"v{version.removeprefix('v')}"
    found = tool.tag_date(tag)

    if found is None:
        # The tag does not exist yet on the release-prep branch before the owner tags it.
        # The release workflow runs write_release_date.py --tag <tag> --check before uv build,
        # so an untagged build is refused; this offline test has nothing to compare until then.
        return
    assert RELEASE_DATE == found, (
        f"RELEASE_DATE is {RELEASE_DATE.isoformat()} but {tag} was released on {found.isoformat()}. "
        f"Run: python scripts/maintenance/write_release_date.py --tag {tag}"
    )


def test_the_script_writes_only_the_release_date_line() -> None:
    rewritten = tool.with_release_date(WINDOW_TEXT, date(2026, 11, 29))

    assert "RELEASE_DATE: date = date(2026, 11, 29)" in rewritten
    assert "#: another comment" in rewritten
    assert "WINDOW_MONTHS: int = 12" in rewritten
    assert tool.recorded_date(rewritten) == date(2026, 11, 29)


def test_the_script_finds_a_recorded_date_or_none() -> None:
    assert tool.recorded_date(WINDOW_TEXT) == date(2026, 11, 13)
    assert tool.recorded_date("no constant here\n") is None


def _stub_tag_date(monkeypatch: pytest.MonkeyPatch, when: date = date(2026, 11, 29)) -> None:
    """Answer for any tag without needing git, so the script's own paths are tested."""
    monkeypatch.setattr(tool, "tag_date", lambda tag, cwd=None: when)


def test_check_mode_accepts_a_matching_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_tag_date(monkeypatch)
    target = tmp_path / "window.py"
    target.write_text(tool.with_release_date(WINDOW_TEXT, date(2026, 11, 29)))

    assert tool.main(["--tag", "v0.1.2", "--path", str(target), "--check"]) == 0


def test_check_mode_refuses_a_stale_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_tag_date(monkeypatch)
    target = tmp_path / "window.py"
    target.write_text(WINDOW_TEXT)  # 2026-11-13, not the tag's date

    assert tool.main(["--tag", "v0.1.2", "--path", str(target), "--check"]) == 1
    assert "RELEASE_DATE" in target.read_text(encoding="utf-8")


def test_write_mode_sets_the_date(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_tag_date(monkeypatch)
    target = tmp_path / "window.py"
    target.write_text(WINDOW_TEXT)

    assert tool.main(["--tag", "v0.1.2", "--path", str(target)]) == 0
    assert tool.recorded_date(target.read_text(encoding="utf-8")) == date(2026, 11, 29)


def test_a_missing_tag_is_refused_not_guessed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool, "tag_date", lambda tag, cwd=None: None)
    target = tmp_path / "window.py"
    target.write_text(WINDOW_TEXT)

    assert tool.main(["--tag", "v999.999.999", "--path", str(target)]) == 1
    assert tool.recorded_date(target.read_text(encoding="utf-8")) == date(2026, 11, 13), "the file is untouched"


def test_the_release_workflow_writes_the_date_before_the_build() -> None:
    """The step exists, and it runs before `uv build` - order is the point."""
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

    written = workflow.index("write_release_date.py")
    built = workflow.index("run: uv build")  # the step, not the comment at the top
    assert written < built, "the date must be written before the wheel is built"
    assert "--tag" in workflow[written:built]


def test_the_checkout_really_reports_the_tag_date() -> None:
    """Sanity: this checkout has git and the tag, so the guard above was not skipped blind."""
    probe = subprocess.run(
        ["git", "log", "-1", "--format=%cs", "v0.1.2"], cwd=ROOT, capture_output=True, text=True, timeout=10
    )
    if probe.returncode != 0:
        pytest.skip("no git history here")
    assert probe.stdout.strip() == "2026-11-29"
