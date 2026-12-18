"""Tests for scripts/maintenance/sync_and_refresh.py in temporary git repos.

Local bare remotes only: no network. The real 3D generator is replaced with a
tiny deterministic one, so the tests never pay the 16-second regeneration.
Generated map outputs are gitignored and untracked; the script regenerates them
locally and stages nothing.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "maintenance" / "sync_and_refresh.py"
FAKE_MAP = """from pathlib import Path

Path("docs").mkdir(exist_ok=True)
Path("scripts").mkdir(exist_ok=True)
Path("docs/nodes.csv").write_text("nodes\\n", encoding="utf-8")
Path("docs/links.csv").write_text("links\\n", encoding="utf-8")
Path("scripts/3d_map_data.json").write_text("{}\\n", encoding="utf-8")
Path("scripts/3d_map_sizes.json").write_text("{}", encoding="utf-8")
"""
FAKE_CONTENT = {
    "docs/nodes.csv": "nodes\n",
    "docs/links.csv": "links\n",
    "scripts/3d_map_data.json": "{}\n",
    "scripts/3d_map_sizes.json": "{}",
}
MAP_OUTPUTS = tuple(FAKE_CONTENT)
GITIGNORE = "\n".join(MAP_OUTPUTS) + "\n"


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit_all(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)


def _make_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Return (repo, bare origin). The repo is a clone-like checkout with origin set."""
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(bare))
    repo = tmp_path / "repo"
    _git(tmp_path, "init", "-b", "main", str(repo))
    _git(repo, "config", "user.email", "test@example.test")
    _git(repo, "config", "user.name", "Test User")

    _write(repo / "README.md", "base\n")
    _write(repo / "conflict.txt", "base\n")
    _write(repo / ".gitignore", GITIGNORE)
    _write(repo / "scripts" / "maintenance" / "sync_and_refresh.py", SCRIPT.read_text(encoding="utf-8"))
    _write(repo / "scripts" / "map_3d" / "generate_3d_map.py", FAKE_MAP)
    _commit_all(repo, "base")
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-u", "origin", "main")
    _git(bare, "symbolic-ref", "HEAD", "refs/heads/main")
    return repo, bare


def _advance_remote(tmp_path: Path, bare: Path, *, path: str, text: str, message: str = "main advance") -> None:
    writer = tmp_path / "writer"
    _git(tmp_path, "clone", "-b", "main", str(bare), str(writer))
    _git(writer, "config", "user.email", "test@example.test")
    _git(writer, "config", "user.name", "Test User")
    _write(writer / path, text)
    _commit_all(writer, message)
    _git(writer, "push", "origin", "main")


def _run(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(repo / "scripts" / "maintenance" / "sync_and_refresh.py")],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _assert_map_generated_locally_and_untracked(repo: Path) -> None:
    for path, expected in FAKE_CONTENT.items():
        assert (repo / path).read_text(encoding="utf-8") == expected, path
    assert _git(repo, "diff", "--cached", "--name-only").stdout.strip() == "", "sync staged something"
    assert _git(repo, "status", "--porcelain").stdout.strip() == "", "generated map outputs dirtied git status"


def test_refuses_a_detached_head(tmp_path: Path) -> None:
    repo, _bare = _make_repo(tmp_path)
    _git(repo, "checkout", "--detach", "HEAD")

    result = _run(repo)

    assert result.returncode != 0
    assert "detached HEAD" in result.stdout
    assert "branch" in result.stdout.lower()


def test_refuses_a_dirty_tree_and_names_the_file(tmp_path: Path) -> None:
    repo, _bare = _make_repo(tmp_path)
    _write(repo / "README.md", "uncommitted change\n")

    result = _run(repo)

    assert result.returncode != 0
    assert "Refusing" in result.stdout
    assert "README.md" in result.stdout


def test_up_to_date_regenerates_local_map_and_stages_nothing(tmp_path: Path) -> None:
    repo, _bare = _make_repo(tmp_path)

    result = _run(repo)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "already up to date" in result.stdout
    assert "Map: regenerated local" in result.stdout
    assert "nothing staged" in result.stdout
    _assert_map_generated_locally_and_untracked(repo)


def test_behind_merges_regenerates_without_staging_and_is_idempotent(tmp_path: Path) -> None:
    repo, bare = _make_repo(tmp_path)
    _advance_remote(tmp_path, bare, path="README.md", text="main change\n")

    first = _run(repo)

    assert first.returncode == 0, first.stdout + first.stderr
    assert "brought 1 commit" in first.stdout
    assert "Map: regenerated local" in first.stdout
    assert "Next: run the tests" in first.stdout
    _assert_map_generated_locally_and_untracked(repo)
    _git(repo, "merge-base", "--is-ancestor", "origin/main", "HEAD")

    second = _run(repo)

    assert second.returncode == 0, second.stdout + second.stderr
    assert "already up to date" in second.stdout
    assert "Map: regenerated local" in second.stdout
    _assert_map_generated_locally_and_untracked(repo)


def test_conflict_aborts_and_names_the_files(tmp_path: Path) -> None:
    repo, bare = _make_repo(tmp_path)
    _advance_remote(tmp_path, bare, path="conflict.txt", text="main side\n")
    _write(repo / "conflict.txt", "branch side\n")
    _commit_all(repo, "branch side")

    result = _run(repo)

    assert result.returncode != 0
    assert "Merge aborted" in result.stdout
    assert "conflict.txt" in result.stdout
    assert "branch owner" in result.stdout
    assert not (repo / ".git" / "MERGE_HEAD").exists()
