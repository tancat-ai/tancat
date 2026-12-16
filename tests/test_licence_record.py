"""Guard: the dependency licence record is current with ``uv.lock``.

``docs/licenses/DEPENDENCIES.md`` is generated from the lock (see
``scripts/maintenance/licence_record.py``). A lock bump, a dropped dependency,
a version change or a hand-edit of the tables that is not regenerated makes the
record wrong, which matters because it is the licence evidence a customer or
store review reads. These tests pin the committed record as current and pin the
guard that catches each kind of drift.
"""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GUARD_SCRIPT = PROJECT_ROOT / "scripts" / "maintenance" / "licence_record.py"
AUTOFIX_SCRIPT = PROJECT_ROOT / "scripts" / "maintenance" / "licence_autofix.py"


def _load_guard() -> Any:
    spec = importlib.util.spec_from_file_location("licence_record", GUARD_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_autofix() -> Any:
    spec = importlib.util.spec_from_file_location("licence_autofix", AUTOFIX_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, timeout=60)
    return result.stdout


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)


def _record_text() -> str:
    return (PROJECT_ROOT / "docs" / "licenses" / "DEPENDENCIES.md").read_text(encoding="utf-8")


def test_write_preserves_metadata_for_platform_gated_packages(tmp_path: Path, monkeypatch: Any) -> None:
    """--write on a host that cannot see colorama/tzdata must not erase their facts."""
    guard = _load_guard()
    target = tmp_path / "DEPENDENCIES.md"
    target.write_text(_record_text(), encoding="utf-8")
    monkeypatch.setattr(guard, "_collect_metadata", lambda: {})

    guard.write(target)

    written = target.read_text(encoding="utf-8")
    assert written == _record_text(), "write with no fresh metadata should preserve the committed facts"
    assert guard.check(written, path=target) == []


def test_guard_can_target_a_worktree_via_env_root(tmp_path: Path, monkeypatch: Any) -> None:
    """The scheduled workflow runs trusted scripts against a PR worktree."""
    root = tmp_path / "pr-worktree"
    (root / "docs" / "licenses").mkdir(parents=True)
    shutil.copy(PROJECT_ROOT / "uv.lock", root / "uv.lock")
    shutil.copy(PROJECT_ROOT / "pyproject.toml", root / "pyproject.toml")
    shutil.copy(PROJECT_ROOT / "docs" / "licenses" / "DEPENDENCIES.md", root / "docs" / "licenses" / "DEPENDENCIES.md")
    monkeypatch.setenv("TANCAT_REPO_ROOT", str(root))

    guard = _load_guard()

    assert guard.REPO_ROOT == root.resolve()
    assert guard.OUTPUT == root.resolve() / "docs" / "licenses" / "DEPENDENCIES.md"
    assert guard.check() == []


def test_committed_record_matches_uv_lock() -> None:
    """The record in the repo must describe the packages in uv.lock."""
    guard = _load_guard()
    assert guard.check() == []


def test_version_drift_is_detected() -> None:
    """A dependency bumped in the lock but not in the record fails the guard."""
    import re

    guard = _load_guard()
    text = _record_text()
    # Derive the row from the record: a hard-coded version stops matching after the
    # very bump this test exists to catch (t-1537, playwright 1.63.0 -> 1.65.2).
    match = re.search(r"\| playwright \| ([\d.]+) \|", text)
    assert match, "the record lists no playwright row"
    current = match.group(1)
    older = "0.0.1" if current != "0.0.1" else "0.0.2"
    stale = text.replace(f"| playwright | {current} |", f"| playwright | {older} |", 1)
    assert stale != text

    problems = guard.check(stale)

    assert any("playwright" in p and older in p for p in problems), problems


def test_dropped_dependency_left_in_the_record_is_detected() -> None:
    """A dependency removed from the lock but still listed fails the guard."""
    guard = _load_guard()
    text = _record_text()
    header = "| Package | Version | Licence | URL |\n|---|---|---|---|\n"
    stale = text.replace(
        header,
        header + "| openai | 3.13.0 | Apache-2.0 | https://github.com/openai/openai-python |\n",
        1,
    )
    assert stale != text

    problems = guard.check(stale)

    assert any("openai" in p for p in problems), problems


def test_missing_package_is_detected() -> None:
    """A lock package absent from the appendix fails the guard."""
    guard = _load_guard()
    text = _record_text()
    # The row is read from the record rather than hardcoded: altair's licence cell carries
    # a copyright suffix that pip-licenses changes between runs (t-1651).
    rows = [line for line in text.splitlines() if line.startswith("| altair |")]
    assert rows, "the record has no altair row"
    stale = text.replace(rows[0] + "\n", "", 1)
    assert stale != text

    problems = guard.check(stale)

    assert any("altair" in p for p in problems), problems


def test_wrong_appendix_count_is_detected() -> None:
    """A stale package count in the appendix title fails the guard."""
    guard = _load_guard()
    text = _record_text()
    match = re.search(r"## Appendix: full locked set \((\d+) entries\)", text)
    assert match is not None, "the appendix title is missing from the record"
    actual = match.group(1)
    wrong = str(int(actual) + 6)
    stale = text.replace(f"({actual} entries)", f"({wrong} entries)", 1)
    assert stale != text

    problems = guard.check(stale)

    assert any(wrong in p and actual in p for p in problems), problems


def test_autofix_allows_a_dependency_metadata_only_pr() -> None:
    """A lock bump (with pyproject/record) is the only shape that may be auto-fixed."""
    autofix = _load_autofix()

    ok, reason = autofix.eligible(["uv.lock", "pyproject.toml", "docs/licenses/DEPENDENCIES.md"])

    assert ok, reason
    assert "every changed file is dependency metadata" in reason


def test_autofix_allows_a_pr_that_only_bumps_the_lock() -> None:
    autofix = _load_autofix()

    ok, reason = autofix.eligible(["uv.lock"])

    assert ok, reason


def test_autofix_refuses_a_pr_that_edits_code_alongside_a_bump() -> None:
    """Never commit to a PR that touches source or test code."""
    autofix = _load_autofix()

    ok, reason = autofix.eligible(["uv.lock", "src/orchestrator.py"])

    assert not ok
    assert "src/orchestrator.py" in reason


def test_autofix_sees_a_deleted_source_file_in_the_git_diff(tmp_path: Path) -> None:
    """A PR that deletes code must not slip past the guard as a lock-only diff."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    _commit(repo, "base")

    _git(repo, "checkout", "-b", "feature")
    (repo / "src" / "app.py").unlink()
    (repo / "uv.lock").write_text("version = 2\n", encoding="utf-8")
    _commit(repo, "lock bump that also deletes code")

    autofix = _load_autofix()
    changed = autofix.changed_between("main", "feature", repo)
    assert "src/app.py" in changed, changed
    assert "uv.lock" in changed, changed
    ok, reason = autofix.eligible(changed)
    assert not ok
    assert "src/app.py" in reason


def test_autofix_refuses_when_the_lockfile_did_not_change() -> None:
    autofix = _load_autofix()

    ok, reason = autofix.eligible(["pyproject.toml", "docs/licenses/DEPENDENCIES.md"])

    assert not ok
    assert "uv.lock did not change" in reason


def test_autofix_accepts_only_the_record_changed_by_the_generator() -> None:
    autofix = _load_autofix()

    ok, reason = autofix.only_record_changed(["docs/licenses/DEPENDENCIES.md"])

    assert ok, reason
    assert "only docs/licenses/DEPENDENCIES.md changed" in reason


def test_autofix_refuses_generator_changes_beyond_the_record() -> None:
    """If --write touches another file, the workflow must not commit it."""
    autofix = _load_autofix()

    ok, reason = autofix.only_record_changed(["docs/licenses/DEPENDENCIES.md", "uv.lock"])

    assert not ok
    assert "uv.lock" in reason
    assert "refusing" in reason or "other than" in reason


def test_autofix_refuses_an_empty_generator_diff() -> None:
    autofix = _load_autofix()

    ok, reason = autofix.only_record_changed([])

    assert not ok
    assert "did not change" in reason
