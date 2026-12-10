#!/usr/bin/env python3
"""Sync the branch with origin/main and refresh the 3D map, without committing.

One command for the three steps people skip before pushing:

1. fetch origin and merge origin/main (never rebase, force or amend);
2. regenerate the 3D map with scripts/map_3d/generate_3d_map.py;
3. stage the three map outputs if they changed.

The generator also rewrites ``scripts/3d_map_sizes.json`` - the line counts the
viewer draws node size from. It is gitignored and deliberately not staged: numbers
in the committed map are what made every merge conflict (d-0234).

It refuses on a detached HEAD and on a dirty tree, aborts a conflicted merge
and names the files (the branch owner resolves them by hand), and never commits
anything itself. Running it twice is safe: the second run says there is nothing
to do.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "origin/main"
MAP_OUTPUTS = ("docs/nodes.csv", "docs/links.csv", "scripts/3d_map_data.json")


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
    # The map outputs from an earlier run are this script's own work; every
    # other change is the person's and must not be folded into the merge.
    dirty = [(code, path) for code, path in rows if path not in MAP_OUTPUTS]
    if not dirty:
        return False
    print("Refusing: the working tree has staged or unstaged changes:")
    for code, path in dirty[:20]:
        print(f"  {code} {path}")
    if len(dirty) > 20:
        print(f"  ... and {len(dirty) - 20} more")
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


def _refresh_map() -> tuple[list[str], list[str]] | None:
    """Regenerate and stage changed map outputs. Returns (changed_now, already_staged)."""
    gen = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "map_3d" / "generate_3d_map.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if gen.returncode != 0:
        print("Map regeneration failed:")
        print(gen.stderr.strip() or gen.stdout.strip())
        return None

    changed = [p for p in _run(["git", "diff", "--name-only", "--", *MAP_OUTPUTS]).stdout.splitlines() if p]
    already_staged = [
        p for p in _run(["git", "diff", "--cached", "--name-only", "--", *MAP_OUTPUTS]).stdout.splitlines() if p
    ]
    if changed:
        _run(["git", "add", *changed])
    return changed, already_staged


def main() -> int:
    if _refuse_detached():
        return 2
    if _refuse_dirty():
        return 2

    merged = _merge()
    if merged is None:
        return 1
    brought, _ = merged

    refreshed = _refresh_map()
    if refreshed is None:
        return 1
    changed, already_staged = refreshed

    if brought:
        print(f"Main: brought {brought} commit(s).")
    else:
        print("Main: already up to date.")

    if changed:
        print(f"Map: changed and staged {len(changed)} file(s):")
        for path in changed:
            print(f"  {path}")
    elif already_staged:
        print(f"Map: already staged from an earlier run ({len(already_staged)} file(s)).")
    else:
        print("Map: unchanged.")

    if brought == 0 and not changed:
        if already_staged:
            print(
                "Nothing to do: the branch is level with origin/main and the map is already staged. "
                "Run the tests, then commit."
            )
        else:
            print("Nothing to do: the branch is level with origin/main and the map is fresh.")
        return 0

    print("Next: run the tests, then commit. This script does not commit.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
