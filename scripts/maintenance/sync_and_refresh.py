#!/usr/bin/env python3
"""Sync the branch with origin/main and regenerate the local 3D map, without committing.

One command for the steps people skip before pushing:

1. fetch origin and merge origin/main (never rebase, force or amend);
2. regenerate the local, gitignored 3D map with ``scripts/map_3d/generate_3d_map.py``.

The generated map outputs (``docs/nodes.csv``, ``docs/links.csv``,
``scripts/3d_map_data.json`` and ``scripts/3d_map_sizes.json``) are **not tracked**
(owner, 2026-12-18, d-0234): they are developer aids rebuilt on demand, so this script
stages nothing and never commits. The working tree stays clean because the outputs
are gitignored.

It refuses on a detached HEAD and on a dirty tracked tree, aborts a conflicted merge
and names the files (the branch owner resolves them by hand), and never commits
anything itself. Running it twice is safe: the second run merges nothing and rebuilds
the local map again.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "origin/main"
MAP_OUTPUTS = ("docs/nodes.csv", "docs/links.csv", "scripts/3d_map_data.json", "scripts/3d_map_sizes.json")


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True)


def _status_rows() -> list[tuple[str, str]]:
    result = _run(["git", "status", "--porcelain"])
    rows: list[tuple[str, str]] = []
    for line in result.stdout.splitlines():
        if len(line) < 4:
            continue
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        rows.append((line[:2], path))
    return rows


def _refuse_detached() -> bool:
    result = _run(["git", "symbolic-ref", "-q", "--short", "HEAD"])
    if result.returncode == 0:
        return False
    print("Refusing: this checkout is on a detached HEAD.")
    print("A reviewer's pinned copy must not be moved. Check out the branch first, then run this again.")
    return True


def _refuse_dirty() -> bool:
    rows = _status_rows()
    if not rows:
        return False
    print("Refusing: the working tree has staged or unstaged changes:")
    for code, path in rows[:20]:
        print(f"  {code} {path}")
    if len(rows) > 20:
        print(f"  ... and {len(rows) - 20} more")
    print("Commit or stash them first. This script will not mix your work into a merge.")
    return True


def _merge() -> tuple[int, int] | None:
    """Fetch and merge origin/main. Returns (commits_brought, 0) or None on conflict."""
    fetched = _run(["git", "fetch", "origin"])
    if fetched.returncode != 0:
        print("Could not fetch origin:")
        print(fetched.stderr.strip() or fetched.stdout.strip())
        return None

    ahead = _run(["git", "rev-list", "--count", f"HEAD..{ORIGIN}"])
    try:
        brought = int(ahead.stdout.strip() or "0")
    except ValueError:
        brought = 0

    merge = _run(["git", "merge", "--no-edit", ORIGIN])
    if merge.returncode == 0:
        return brought, 0

    conflicts = _run(["git", "diff", "--name-only", "--diff-filter=U"]).stdout.splitlines()
    _run(["git", "merge", "--abort"])
    print("Merge aborted: this branch conflicts with origin/main.")
    print("Conflicting files:")
    for path in conflicts or ["(git did not name them after the abort)"]:
        print(f"  {path}")
    print("The branch owner must resolve these by hand, then run this command again.")
    return None


def _refresh_map() -> bool:
    """Regenerate the ignored local map outputs; never stage or commit them."""
    gen = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "map_3d" / "generate_3d_map.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if gen.returncode != 0:
        print("Map regeneration failed:")
        print(gen.stderr.strip() or gen.stdout.strip())
        return False
    return True


def main() -> int:
    if _refuse_detached():
        return 2
    if _refuse_dirty():
        return 2

    merged = _merge()
    if merged is None:
        return 1
    brought, _ = merged

    if not _refresh_map():
        return 1

    if brought:
        print(f"Main: brought {brought} commit(s).")
    else:
        print("Main: already up to date.")

    print("Map: regenerated local gitignored outputs (nothing staged):")
    for path in MAP_OUTPUTS:
        print(f"  {path}")

    print("Next: run the tests, then commit. This script does not stage or commit map outputs.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
