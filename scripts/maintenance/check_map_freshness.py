#!/usr/bin/env python3
"""Fast check: does docs/nodes.csv list exactly the files the repository has?

The map's index is the file list. Every stored line count used to be checked here,
and that was the wrong question: a count changes on every edit, so a commit that
touched any file needed a regeneration, and three merges in one day conflicted on the
generated data (d-0234, owner 2026-12-10). The counts are no longer committed
(``scripts/3d_map_sizes.json``, gitignored), so this check asks the one thing that
still matters:

- every tracked file the map selects is **in** ``docs/nodes.csv``; and
- every label in ``docs/nodes.csv`` is still a tracked file the map selects.

A file added or removed therefore still fails until the map is regenerated - the case
where a regeneration is always the right answer - and a hundred edited files with the
same names pass without touching the map.

It never runs the generator: ``git ls-files`` plus the shared selection rule, so it
stays a fraction of a second.
"""

from __future__ import annotations

import csv
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NODES = ROOT / "docs" / "nodes.csv"
MAP_DIR = ROOT / "scripts" / "map_3d"
FIX = (
    "the file map is stale - run python scripts/map_3d/generate_3d_map.py "
    "and stage docs/nodes.csv, docs/links.csv and scripts/3d_map_data.json"
)


def _plain(label: str) -> str:
    """A label without the ``./`` the indexes write."""
    text = str(label or "").strip()
    return text[2:] if text.startswith("./") else text


def map_drift(indexed: Iterable[str], expected: Iterable[str]) -> tuple[list[str], list[str]]:
    """``(vanished, missing)``: stale labels, and files the map has never listed.

    Both are one answer - regenerate - but they read differently to a person: a
    vanished file's entry is a path the repository no longer has, and a missing file is
    architecture nobody can see on the map.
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


def main() -> int:
    sys.path.insert(0, str(MAP_DIR))
    from index_selection import select_indexed_files

    ok, message = check(NODES, select_indexed_files(ROOT))
    print(message)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
