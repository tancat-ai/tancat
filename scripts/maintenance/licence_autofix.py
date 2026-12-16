#!/usr/bin/env python3
"""Guard for the workflow that refreshes the dependency licence record.

The licence record (``docs/licenses/DEPENDENCIES.md``) is generated from
``uv.lock``. When a dependency pull request leaves it stale, the CI workflow
runs ``scripts/maintenance/licence_record.py --write`` and commits the result
back to the pull request branch.

This module holds the guards that decide whether that is allowed:

- **dependency metadata only** - ``uv.lock`` must have changed, and every
  changed file must be one of ``uv.lock``, ``pyproject.toml`` or the record
  itself. The diff includes added, modified, renamed and deleted files, so a PR
  that removes code is refused as firmly as one that edits or adds it.
- **the record is actually stale** - ``licence_record.py --check`` must report
  drift; a current record needs no commit.
- **only the record may change** - after the generator runs, the working tree
  may contain a change to ``docs/licenses/DEPENDENCIES.md`` and nothing else.

Usage (called by ``.github/workflows/licence-record-autofix.yml``):
    python scripts/maintenance/licence_autofix.py path-guard --base <sha> --head <ref>
    python scripts/maintenance/licence_autofix.py decide --base <sha> --head HEAD
    python scripts/maintenance/licence_autofix.py verify-worktree
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
import licence_record

#: ``TANCAT_REPO_ROOT`` lets the schedule workflow run these trusted scripts
#: against a linked worktree of a Dependabot PR branch.
REPO_ROOT = Path(os.environ.get("TANCAT_REPO_ROOT", Path(__file__).resolve().parents[2])).resolve()

LOCKFILE = "uv.lock"
RECORD = "docs/licenses/DEPENDENCIES.md"

#: The only files a pull request may touch for the automated refresh to run.
ALLOWED_PATHS = frozenset({LOCKFILE, "pyproject.toml", RECORD})


def _git(args: Sequence[str], repo: Path = REPO_ROOT) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return result.stdout


def changed_between(base: str, head: str = "HEAD", repo: Path = REPO_ROOT) -> list[str]:
    """Every file changed on *head* since the merge-base with *base*.

    No ``--diff-filter`` and ``--no-renames`` on purpose: deleted files and both
    sides of a rename must be seen by the path guard. A PR that deletes code is
    still a PR that changes code.
    """
    ancestor = _git(["merge-base", head, base], repo).strip()
    output = _git(["diff", "--name-only", "--no-renames", ancestor, head], repo)
    return [line.strip() for line in output.splitlines() if line.strip()]


def eligible(changed_files: Iterable[str]) -> tuple[bool, str]:
    """Whether a pull request's changed files allow the automated refresh."""
    changed = {path.strip() for path in changed_files if path.strip()}
    if LOCKFILE not in changed:
        return False, f"{LOCKFILE} did not change on this pull request"
    forbidden = sorted(changed - ALLOWED_PATHS)
    if forbidden:
        shown = ", ".join(forbidden[:10])
        if len(forbidden) > 10:
            shown += f" (+{len(forbidden) - 10} more)"
        return False, f"the pull request changes files outside dependency metadata: {shown}"
    return True, f"{LOCKFILE} changed and every changed file is dependency metadata or the licence record"


def only_record_changed(changed_files: Iterable[str]) -> tuple[bool, str]:
    """Whether the generator touched the record and nothing else."""
    changed = {path.strip() for path in changed_files if path.strip()}
    extra = sorted(changed - {RECORD})
    if extra:
        return False, f"the generator changed files other than {RECORD}: {', '.join(extra)}"
    if RECORD not in changed:
        return False, f"the generator did not change {RECORD}; refusing to make an empty commit"
    return True, f"only {RECORD} changed"


def worktree_changes(repo: Path = REPO_ROOT) -> list[str]:
    """Paths reported by ``git status --porcelain`` in *repo*."""
    output = _git(["status", "--porcelain", "--untracked-files=all"], repo)
    paths: list[str] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        path = line[3:].strip()
        if " -> " in path:
            old, new = path.split(" -> ", 1)
            paths.extend([old.strip('"'), new.strip('"')])
        else:
            paths.append(path.strip('"'))
    return paths


def _write_outputs(path: str | None, values: dict[str, str]) -> None:
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value.replace(chr(10), ' ')}\n")


def path_guard(base: str, head: str, github_output: str | None) -> int:
    ok, reason = eligible(changed_between(base, head))
    print(reason)
    _write_outputs(github_output, {"eligible": "true" if ok else "false", "reason": reason})
    return 0


def decide(base: str, head: str, github_output: str | None) -> int:
    ok, reason = eligible(changed_between(base, head))
    if not ok:
        print(f"skip: {reason}")
        _write_outputs(github_output, {"fix": "false", "reason": reason})
        return 0

    problems = licence_record.check()
    if not problems:
        reason = "the dependency licence record is already current"
        print(f"skip: {reason}")
        _write_outputs(github_output, {"fix": "false", "reason": reason})
        return 0

    reason = f"the dependency licence record is stale: {problems[0]}"
    print(f"fix: {reason}")
    _write_outputs(github_output, {"fix": "true", "reason": reason})
    return 0


def verify_worktree() -> int:
    ok, reason = only_record_changed(worktree_changes())
    if not ok:
        print(f"REFUSED: {reason}", file=sys.stderr)
        return 1
    print(reason)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    guard = sub.add_parser("path-guard", help="Check the PR touches dependency metadata only")
    guard.add_argument("--base", required=True)
    guard.add_argument("--head", default="HEAD")
    guard.add_argument("--github-output", default=None)

    choose = sub.add_parser("decide", help="Check the path guard and whether the record is stale")
    choose.add_argument("--base", required=True)
    choose.add_argument("--head", default="HEAD")
    choose.add_argument("--github-output", default=None)

    sub.add_parser("verify-worktree", help="Refuse if the generator changed anything but the record")

    args = parser.parse_args(argv)
    if args.command == "path-guard":
        return path_guard(args.base, args.head, args.github_output)
    if args.command == "decide":
        return decide(args.base, args.head, args.github_output)
    return verify_worktree()


if __name__ == "__main__":
    raise SystemExit(main())
