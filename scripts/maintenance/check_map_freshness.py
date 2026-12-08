#!/usr/bin/env python3
"""Fast check: does docs/nodes.csv still record each tracked file's line count?

The 3D map stores a line count per file. ``tests/test_map_3d_indexes.py``
catches a stale count in CI, but the message is only the mismatch. This check
is the same comparison without the 16-second regeneration: it reads the sizes
already in ``docs/nodes.csv``, counts the tracked text files on disk, and exits
1 with every mismatch. It never runs the generator.

Text files are counted the fast way: count LF bytes, count lone CR bytes, and
add one for a final line without a newline. That is the same number the
generator's text reader produces for valid UTF-8. Binary/model files are
skipped when unchanged (the CI map test still covers them); a binary file that
is changed in the working tree or index is counted with the exact text reader.
"""

from __future__ import annotations

import csv
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NODES = ROOT / "docs" / "nodes.csv"
FIX = (
    "the file map is stale - run python scripts/map_3d/generate_3d_map.py "
    "and stage docs/nodes.csv, docs/links.csv and scripts/3d_map_data.json"
)

#: Suffixes the map counts as lines but that are not read as text in the fast
#: path. A changed one is still checked with the exact reader.
BINARY_SUFFIXES = frozenset(
    {
        ".bin",
        ".gif",
        ".gz",
        ".ico",
        ".jpeg",
        ".jpg",
        ".onnx",
        ".otf",
        ".pdf",
        ".png",
        ".pth",
        ".safetensors",
        ".tar",
        ".ttf",
        ".woff",
        ".woff2",
        ".zip",
    }
)


def _tracked() -> set[str]:
    """Every tracked path, as git spells it (forward slashes, no ./)."""
    result = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True)
    return {name for name in result.stdout.decode("utf-8").split("\0") if name}


def _changed() -> set[str]:
    """Paths changed in the index or the working tree, so binary files can be checked exactly."""
    changed: set[str] = set()
    for args in (["diff", "--cached", "--name-only", "-z"], ["diff", "--name-only", "-z"]):
        result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True)
        changed.update(name for name in result.stdout.decode("utf-8").split("\0") if name)
    return changed


def _label(value: str) -> str:
    return value[2:] if value.startswith("./") else value


def _fast_line_count(data: bytes) -> int:
    """The generator's text-reader line count, from bytes, without decoding."""
    lf = data.count(b"\n")
    crlf = data.count(b"\r\n")
    lone_cr = data.count(b"\r") - crlf
    final = 1 if data and data[-1:] not in (b"\n", b"\r") else 0
    return lf + lone_cr + final


def _exact_line_count(path: Path) -> int:
    """The generator's own measure: lines read with UTF-8, errors ignored."""
    with path.open(encoding="utf-8", errors="ignore") as handle:
        return sum(1 for _ in handle)


def main() -> int:
    tracked = _tracked()
    changed = _changed()
    mismatches: list[str] = []
    checked = 0
    skipped = 0

    with NODES.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            label = _label(str(row.get("label", "")).strip())
            if not label or label not in tracked:
                continue
            path = ROOT / label
            try:
                if path.suffix.lower() in BINARY_SUFFIXES and label not in changed:
                    skipped += 1
                    continue
                if path.suffix.lower() in BINARY_SUFFIXES or label in changed:
                    actual = _exact_line_count(path)
                else:
                    data = path.read_bytes()
                    if b"\x00" in data[:4096]:
                        if label not in changed:
                            skipped += 1
                            continue
                        actual = _exact_line_count(path)
                    else:
                        actual = _fast_line_count(data)
            except OSError:
                # A tracked path missing from the working tree is the index
                # test's finding, not a size mismatch.
                continue
            recorded = int(row.get("size") or -1)
            checked += 1
            if recorded != actual:
                mismatches.append(f"{label}: recorded {recorded}, actual {actual}")

    if mismatches:
        print("3D map freshness failed:")
        for line in mismatches:
            print(f"  {line}")
        print(FIX)
        return 1

    print(f"3D map is fresh: {checked} tracked text file(s) match; {skipped} binary file(s) skipped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
