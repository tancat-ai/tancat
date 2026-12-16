#!/usr/bin/env python3
"""Pick the .py files the pre-commit mypy parity check must type-check.

The CI type-check job reproduces the local pre-commit mypy hook: only the
in-scope Python files a change touched are checked (tests included; scripts,
fixtures, generated tests and scratch folders excluded).

An old branch compared against the current tip of its base branch sees every
file main changed since the branch was cut. That is how a Dependabot branch
that only bumped ``uv.lock`` was asked to type-check 82 unrelated files and
tripped on the same module being importable under two names. This script
compares against the merge-base of HEAD and the base ref instead, so only the
branch's own commits count.

Usage:
    python scripts/maintenance/mypy_changed_files.py --base origin/main
    python scripts/maintenance/mypy_changed_files.py --base <sha> --head HEAD
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

#: Paths excluded from the parity check, matching the pre-commit mypy hook.
EXCLUDED = re.compile(r"^(scripts/|fixtures/|generated_tests/|exported_tests/|scratch/|notebooks/)")


def _git(args: Sequence[str], repo: Path) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return result.stdout


def merge_base(base: str, head: str = "HEAD", repo: Path = Path(".")) -> str:
    """The common ancestor of *head* and *base*."""
    return _git(["merge-base", head, base], repo).strip()


def changed_files(base: str, head: str = "HEAD", repo: Path = Path(".")) -> list[str]:
    """In-scope ``.py`` files changed between the merge-base and *head*.

    Deleted files are omitted because mypy would fail trying to read them.
    """
    ancestor = merge_base(base, head, repo)
    output = _git(["diff", "--name-only", "--diff-filter=d", ancestor, head, "--", "*.py"], repo)
    return [path.strip() for path in output.splitlines() if path.strip() and not EXCLUDED.match(path.strip())]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Base branch ref or commit (e.g. origin/main or a sha)")
    parser.add_argument("--head", default="HEAD", help="Head ref or commit (default: HEAD)")
    parser.add_argument("--repo", default=".", help="Repository root (default: current directory)")
    args = parser.parse_args(argv)

    try:
        paths = changed_files(args.base, args.head, Path(args.repo).resolve())
    except subprocess.CalledProcessError as error:
        print(f"mypy_changed_files: git failed: {error.stderr.strip()}", file=sys.stderr)
        return 1
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
