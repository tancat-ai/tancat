"""The mypy parity file picker compares against the merge-base, not the base tip."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = PROJECT_ROOT / "scripts" / "maintenance" / "mypy_changed_files.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("mypy_changed_files", SCRIPT)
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


def _repo_with_moved_base(tmp_path: Path) -> Path:
    """A temp repo: main moves ahead after a feature branch is cut.

    main modifies a file and adds another after the branch point; the feature
    branch adds a test, edits an excluded script and deletes an old test.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "tests").mkdir()
    (repo / "scripts").mkdir()
    (repo / "tests" / "test_common.py").write_text("def test_common():\n    pass\n", encoding="utf-8")
    (repo / "tests" / "test_old.py").write_text("def test_old():\n    pass\n", encoding="utf-8")
    (repo / "scripts" / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    _commit(repo, "base")

    _git(repo, "checkout", "-b", "feature")
    (repo / "tests" / "test_feature.py").write_text("def test_feature():\n    pass\n", encoding="utf-8")
    (repo / "scripts" / "helper.py").write_text("VALUE = 2\n", encoding="utf-8")
    (repo / "tests" / "test_old.py").unlink()
    _commit(repo, "feature change")

    _git(repo, "checkout", "main")
    (repo / "tests" / "test_common.py").write_text("def test_common():\n    assert True\n", encoding="utf-8")
    (repo / "tests" / "test_main_later.py").write_text("def test_main_later():\n    pass\n", encoding="utf-8")
    _commit(repo, "main moves on")
    return repo


def test_changed_files_uses_the_merge_base_not_the_base_tip(tmp_path: Path) -> None:
    repo = _repo_with_moved_base(tmp_path)
    picker = _load()

    picked = picker.changed_files("main", "feature", repo)

    assert picked == ["tests/test_feature.py"], picked
    assert "tests/test_common.py" not in picked, "a file main edited after the branch cut must not be picked"
    assert "tests/test_main_later.py" not in picked, "a file added on main must not be picked"
    assert "scripts/helper.py" not in picked, "scripts/ are excluded by the parity scope"
    assert "tests/test_old.py" not in picked, "deleted files cannot be type-checked"


def test_cli_prints_only_the_branchs_in_scope_files(tmp_path: Path) -> None:
    repo = _repo_with_moved_base(tmp_path)

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--base", "main", "--head", "feature", "--repo", str(repo)],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["tests/test_feature.py"]
