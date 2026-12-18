#!/usr/bin/env python3
"""Check the local (untracked) 3D map against the repository file list.

The generated map outputs are a developer aid and are **not committed** (owner,
2026-12-18, d-0234): ``docs/nodes.csv``, ``docs/links.csv`` and
``scripts/3d_map_data.json`` are gitignored and rebuilt on demand by
``scripts/map_3d/generate_3d_map.py``. A clean checkout has none of them.

This script therefore:

- fails if someone tracks a generated map output again;
- passes with a note on a clean checkout where no local map exists;
- when a local ``docs/nodes.csv`` exists, asks whether it lists exactly the tracked
  files the generator selects (a miss means run the generator locally - nothing is
  staged or committed).

The pure :func:`check` helper is still used by the map tests with temporary files.
"""

from __future__ import annotations

import csv
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NODES = ROOT / "docs" / "nodes.csv"
MAP_DIR = ROOT / "scripts" / "map_3d"
TRACKED_OUTPUTS = (
    "docs/nodes.csv",
    "docs/links.csv",
    "scripts/3d_map_data.json",
    "scripts/3d_map_sizes.json",
)
FIX = (
    "the local map is stale - run python scripts/map_3d/generate_3d_map.py "
    "to rebuild the gitignored map (nothing is staged or committed)"
)


def _plain(label: str) -> str:
    """A label without the ``./`` the indexes write."""
    text = str(label or "").strip()
    return text[2:] if text.startswith("./") else text


def map_drift(indexed: Iterable[str], expected: Iterable[str]) -> tuple[list[str], list[str]]:
    """``(vanished, missing)``: stale labels, and files the map has never listed.

    Both are one answer - regenerate locally - but they read differently to a person:
    a vanished file's entry is a path the repository no longer has, and a missing file
    is architecture nobody can see on the local map.
    """
    have = {_plain(label) for label in indexed if _plain(label)}
    want = {_plain(label) for label in expected if _plain(label)}
    return sorted(have - want), sorted(want - have)


def check(nodes_path: Path, expected: Iterable[str]) -> tuple[bool, str]:
    """Compare one ``nodes.csv`` with *expected*; ``(ok, message)``, never raising."""
    try:
        with nodes_path.open(encoding="utf-8", newline="") as handle:
            indexed = [str(row.get("label", "")) for row in csv.DictReader(handle)]
    except OSError as exc:
        return False, f"{nodes_path} could not be read: {exc}. {FIX}"

    vanished, missing = map_drift(indexed, expected)
    if not vanished and not missing:
        return True, f"3D map is fresh: {len({_plain(v) for v in indexed})} file(s), list matches the repository."

    lines = ["3D map freshness failed:"]
    if missing:
        lines.append(f"  {len(missing)} tracked file(s) are not in the map: " + ", ".join(missing[:10]))
    if vanished:
        lines.append(f"  {len(vanished)} mapped path(s) no longer exist: " + ", ".join(vanished[:10]))
    lines.append(FIX)
    return False, "\n".join(lines)


def tracked_outputs() -> list[str]:
    """Generated map outputs that are currently tracked in git (must stay empty)."""
    result = subprocess.run(
        ["git", "ls-files", "-z", "--", *TRACKED_OUTPUTS],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return []
    return sorted(name for name in result.stdout.split("\0") if name)


def main() -> int:
    tracked = tracked_outputs()
    if tracked:
        print("3D map freshness failed: generated map outputs must not be tracked:")
        for name in tracked:
            print(f"  {name}")
        print("Remove them from git with: git rm --cached " + " ".join(tracked))
        return 1

    if not NODES.exists():
        print(
            "3D map freshness: generated map outputs are not committed; nothing to check. "
            "Run python scripts/map_3d/generate_3d_map.py to build the local map on demand."
        )
        return 0

    sys.path.insert(0, str(MAP_DIR))
    from index_selection import select_indexed_files

    ok, message = check(NODES, select_indexed_files(ROOT))
    print(message)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
