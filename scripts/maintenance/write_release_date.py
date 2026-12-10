#!/usr/bin/env python3
"""Write ``RELEASE_DATE`` from the release tag, so a wheel's date cannot drift (t-1721).

The constant in ``src/licensing/window.py`` is the only release date an installed
wheel carries: ``release_date()`` reads the tag in a checkout, but a wheel has no git
history. It was typed as 2026-11-13 while ``v0.1.2`` was released on 2026-11-29, so a
wheel judged 0.1.2 sixteen days early - and a buyer whose update window ended between
those dates was allowed by the wheel and refused by a checkout.

This script is the release step that keeps the two in step: it reads the date of the
tag for the version being built and writes it into ``window.py``. Run it before
``uv build`` (``scripts/release_guard`` style), or by hand when cutting a release:

    python scripts/maintenance/write_release_date.py --tag v0.1.2
    python scripts/maintenance/write_release_date.py --tag v0.1.2 --check

``--check`` writes nothing and exits 1 when the file disagrees, which is what the test
suite and CI use.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WINDOW_FILE = ROOT / "src" / "licensing" / "window.py"

#: The one line this script owns.
_RELEASE_DATE_LINE = re.compile(
    r"^RELEASE_DATE: date = date\((?P<year>\d{4}), (?P<month>\d{1,2}), (?P<day>\d{1,2})\)$", re.M
)


def tag_date(tag: str, *, cwd: Path = ROOT) -> date | None:
    """The date of *tag*'s commit, or ``None`` when the tag is not in this checkout."""
    result = subprocess.run(
        ["git", "log", "-1", "--format=%cs", tag],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    try:
        return date.fromisoformat(result.stdout.strip())
    except ValueError:
        return None


def recorded_date(text: str) -> date | None:
    """``RELEASE_DATE`` as written in *text*, or ``None`` when the line is missing."""
    match = _RELEASE_DATE_LINE.search(text)
    if not match:
        return None
    try:
        return date(int(match.group("year")), int(match.group("month")), int(match.group("day")))
    except ValueError:
        return None


def with_release_date(text: str, when: date) -> str:
    """*text* with its ``RELEASE_DATE`` line set to *when* and nothing else changed."""
    replacement = f"RELEASE_DATE: date = date({when.year}, {when.month}, {when.day})"
    if not _RELEASE_DATE_LINE.search(text):
        raise SystemExit(f"No RELEASE_DATE line to rewrite in the expected form:\n{replacement}")
    return _RELEASE_DATE_LINE.sub(replacement, text, count=1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tag", required=True, help="The release tag, e.g. v0.1.2")
    parser.add_argument("--path", default=str(WINDOW_FILE), help=f"window.py to rewrite (default: {WINDOW_FILE})")
    parser.add_argument("--check", action="store_true", help="Write nothing; exit 1 when the file disagrees")
    args = parser.parse_args(argv)

    target = Path(args.path)
    when = tag_date(args.tag)
    if when is None:
        print(
            f"ERROR: tag {args.tag!r} is not in this checkout, so its date cannot be read. "
            "Fetch the tag (git fetch --tags) and run this again.",
            file=sys.stderr,
        )
        return 1

    text = target.read_text(encoding="utf-8")
    current = recorded_date(text)
    if current == when:
        print(f"RELEASE_DATE is already {when.isoformat()} ({args.tag}).")
        return 0
    if args.check:
        print(
            f"ERROR: RELEASE_DATE is {current.isoformat() if current else '(missing)'} but {args.tag} was "
            f"released on {when.isoformat()}. Run this without --check to write it.",
            file=sys.stderr,
        )
        return 1

    target.write_text(with_release_date(text, when), encoding="utf-8")
    print(f"RELEASE_DATE set to {when.isoformat()} from {args.tag}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
