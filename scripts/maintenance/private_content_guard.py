#!/usr/bin/env python3
"""Blocking private-content guard for the public repository.

Copied from the retired ``kanban.py`` guard so the public tree keeps the same
checks: a tracked file must carry no local home path, old repository-handle
link, removed private ops path, developer-machine shape, or tracked path under
``docs/private/``.

``--check-private`` is the blocking CI gate. It reads the committed public
tree only (``git ls-files``); it never reads ``docs/private/`` except to check
that the directory is not tracked.
"""

from __future__ import annotations

import getpass
import os
import platform
import re
import socket
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
_PRIVATE_DIR = ROOT / "docs" / "private"

#: Relative path of this guard; it contains the regex literals it looks for.
_GUARD_RELATIVE = "scripts/maintenance/private_content_guard.py"

#: Tracked roots that hold fixtures, evidence, or committed run output. Source,
#: tests, and agent notes are outside this list: a home path in a code comment
#: is a different guard's problem, and historical docs are prose (see the
#: CONTRIBUTING note for what this deliberately cannot see).
MACHINE_SCAN_ROOTS: tuple[str, ...] = (
    "fixtures",
    "docs",
    "exported_tests",
    "generated_tests",
    "screenshots",
    "evidence",
    "training_data",
    "scripts/archive",
)

_DOCS_ROOT = "docs"
_MIN_IDENTITY_LEN = 3

#: An ABSOLUTE citation to an ignored directory must name a file (with an
#: extension) or a file:line. The t-0912 scrub publishes the safe relative form
#: (``scratch/gate1_out/...``) and the README says so; only a machine-absolute
#: form is a leak.
_IGNORED_CITATION_RE = re.compile(
    r"(?<![\w.-])(?:[a-z]:/|/)[^\s`'\"<>]*(?:scratch|docs/private|graphify-out"
    r"|\.zvec-grep|evidence)/[^\s`'\"<>]*\.[A-Za-z0-9]{1,8}(?::\d+)?"
)

#: Any absolute Windows / macOS / Linux home path, matched after backslashes
#: are normalised to forward slashes (JSON-escaped paths included).
_HOME_PATH_RE = re.compile(
    r"(?i)(?:[a-z]:/+(?:Users|Documents and Settings)/+|/c/Users/+|/(?:home|Users)/+)"
    r"([^/\s\"'<>]+)"
)

#: An XML/HTML attribute, not the word ``hostname`` in prose.
_HOSTNAME_ATTRIBUTE_RE = re.compile(
    r"<\w+[^>]*\bhostname\s*=\s*['\"][^'\"]+['\"]",
    re.IGNORECASE,
)

#: Private ops files removed from the public tree in j-0587. Stored as path parts
#: so this guard's own source does not carry the literal removed paths.
_PUBLIC_REMOVED_PATH_PARTS: tuple[tuple[str, ...], ...] = (
    ("docs", "security", "license-" + "key-" + "ops.md"),
    ("docs", "launch", "launch-" + "checklist.html"),
    ("docs", "plans", "RESEARCH_" + "contact_" + "email_" + "setup.md"),
)
_PUBLIC_REMOVED_PATHS: tuple[str, ...] = tuple("/".join(parts) for parts in _PUBLIC_REMOVED_PATH_PARTS)

#: The old personal-handle repository URL, matched with or without a host/scheme.
#: Built from parts so the old link does not recur literally in the guarded tree.
_OLD_HANDLE_LINK_RE = re.compile(
    r"(?i)(?:https?://)?(?:www\.)?(?:github\.com/)?" + "laca" + "ttano" + r"/tancat-ai/tancat\b"
)

#: User-profile paths caught across the whole public tree: Windows drive and
#: MSYS forms, plus a case-sensitive macOS ``/Users/<name>`` form (so a URL route
#: like ``/users/@me`` is not a match). Linux ``/home/`` paths stay with the
#: fixture/evidence machine scan, where container home directories do not occur.
_WINDOWS_HOME_PATH_RE = re.compile(r"(?i)(?:[a-z]:/+Users/+|/c/" + r"Users/+)[^/\s\"'<>]+")
_MACOS_HOME_PATH_RE = re.compile(r"/Users/[^/\s\"'<>]+")

_BINARY_SUFFIXES = frozenset(
    {
        ".7z",
        ".bin",
        ".bmp",
        ".db",
        ".gif",
        ".gz",
        ".ico",
        ".jpeg",
        ".jpg",
        ".mp4",
        ".otf",
        ".pdf",
        ".png",
        ".sqlite",
        ".ttf",
        ".webm",
        ".webp",
        ".woff",
        ".woff2",
        ".zip",
    }
)


class DeveloperMachineFinding:
    """One private-content finding in a tracked file."""

    def __init__(self, path: str, line: int, kind: str, matched: str) -> None:
        self.path = path
        self.line = line
        self.kind = kind
        self.matched = matched

    def format(self) -> str:
        """Render as ``file:line: kind: match`` for the CI log."""
        return f"{self.path}:{self.line}: {self.kind}: {self.matched!r}"


_GENERIC_IDENTITIES = frozenset({"admin", "appuser", "actionuser", "root", "runner", "user"})
_GENERIC_MACHINE_NAMES = frozenset({"build", "docker", "localhost", "runner"})


def _developer_identities() -> tuple[set[str], set[str]]:
    """Return the current user and machine names, derived at check time."""
    user_candidates: list[str | None] = [
        os.environ.get("USERNAME"),
        os.environ.get("USER"),
        os.environ.get("LOGNAME"),
    ]
    try:
        user_candidates.append(getpass.getuser())
    except Exception:
        pass
    machine_candidates: list[str | None] = [
        os.environ.get("COMPUTERNAME"),
        os.environ.get("HOSTNAME"),
        socket.gethostname(),
        platform.node(),
    ]
    users = {
        value
        for value in user_candidates
        if value and len(value) >= _MIN_IDENTITY_LEN and value.lower() not in _GENERIC_IDENTITIES
    }
    machines = {
        value
        for value in machine_candidates
        if value and len(value) >= _MIN_IDENTITY_LEN and value.lower() not in _GENERIC_MACHINE_NAMES
    }
    return users, machines


def _is_docs_path(path: Path, root: Path) -> bool:
    """True when *path* is under the docs/ root (prose, not run output)."""
    try:
        relative = path.relative_to(root)
    except ValueError:
        relative = path
    return bool(relative.parts) and relative.parts[0] == _DOCS_ROOT


def _read_text(path: Path) -> str | None:
    """Read a text file; return None for binary or unreadable files."""
    if path.suffix.lower() in _BINARY_SUFFIXES:
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:4096]:
        return None
    return data.decode("utf-8", errors="replace")


def _git_paths(root: Path, *pathspecs: str) -> list[Path]:
    command = ["git", "ls-files", "-z", *pathspecs]
    try:
        completed = subprocess.run(command, cwd=str(root), capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError(f"git ls-files failed: {exc}") from exc
    names = completed.stdout.decode("utf-8", errors="replace").split("\0")
    return [root / name for name in names if name]


def _tracked_machine_paths(root: Path = ROOT) -> list[Path]:
    """Return tracked files under the fixture/evidence/run-output roots."""
    return _git_paths(root, "--", *MACHINE_SCAN_ROOTS)


def _all_tracked_paths(root: Path = ROOT) -> list[Path]:
    """Return every tracked file in the repository."""
    return _git_paths(root)


def developer_machine_findings(
    paths: Iterable[Path],
    *,
    root: Path = ROOT,
) -> list[DeveloperMachineFinding]:
    """Return developer-machine shapes found in *paths*.

    Covers an absolute Windows/macOS/Linux home path, an XML/HTML hostname
    attribute, the current user's name, the current machine name (run output
    only), and an absolute citation to a gitignored path that names a file.
    Docs are scanned for home paths and hostname attributes, but not for plain
    user or machine names: the hostname is also the public handle, and flagging
    it in prose would be a false positive.
    """
    users, machines = _developer_identities()
    user_patterns = [re.compile(rf"(?i)\b{re.escape(value)}\b") for value in users]
    machine_patterns = [re.compile(rf"\b{re.escape(value)}\b") for value in machines]

    findings: list[DeveloperMachineFinding] = []
    seen: set[tuple[str, int, str, str]] = set()
    for path in paths:
        text = _read_text(path)
        if text is None:
            continue
        try:
            relative = path.relative_to(root)
        except ValueError:
            relative = path
        is_docs = _is_docs_path(path, root)
        for line_number, raw_line in enumerate(text.splitlines(), start=1):
            line = raw_line.replace("\\", "/")
            checks: list[tuple[str, str]] = []
            match = _HOME_PATH_RE.search(line)
            if match:
                checks.append(("home path", match.group(0)))
            match = _HOSTNAME_ATTRIBUTE_RE.search(raw_line)
            if match:
                checks.append(("hostname attribute", match.group(0)))
            if not is_docs:
                for pattern in user_patterns:
                    match = pattern.search(raw_line)
                    if match:
                        checks.append(("current username", match.group(0)))
                        break
                for pattern in machine_patterns:
                    match = pattern.search(raw_line)
                    if match:
                        checks.append(("machine name", match.group(0)))
                        break
                match = _IGNORED_CITATION_RE.search(line)
                if match:
                    checks.append(("ignored-path citation", match.group(0)))
            for kind, matched in checks:
                key = (str(relative), line_number, kind, matched)
                if key in seen:
                    continue
                seen.add(key)
                findings.append(
                    DeveloperMachineFinding(
                        path=str(relative),
                        line=line_number,
                        kind=kind,
                        matched=matched,
                    )
                )
    return findings


def developer_machine_check(
    paths: Iterable[Path] | None = None,
    *,
    root: Path = ROOT,
) -> int:
    """Exit 0 if tracked fixture/evidence paths are clean, 1 otherwise."""
    try:
        files = list(paths) if paths is not None else _tracked_machine_paths(root)
    except RuntimeError as exc:
        print(f"ERROR: {exc}")
        return 1
    findings = developer_machine_findings(files, root=root)
    if not findings:
        print("OK: tracked fixtures/evidence carry no developer-machine content")
        return 0
    print("ERROR: tracked fixtures/evidence carry developer-machine content:")
    for finding in findings[:50]:
        print(f"  - {finding.format()}")
    if len(findings) > 50:
        print(f"  ... and {len(findings) - 50} more")
    print("Remove the machine-specific text, or cite a committed relative path instead.")
    return 1


def public_content_findings(
    paths: Iterable[Path],
    *,
    root: Path = ROOT,
) -> list[DeveloperMachineFinding]:
    """Return public-tree leaks: home paths, old handle links, removed private paths.

    Unlike ``developer_machine_findings`` this runs over every tracked text file,
    including root docs, notebooks, tests and source, and checks only these
    durable shapes rather than exact private sentences.
    """
    findings: list[DeveloperMachineFinding] = []
    seen: set[tuple[str, int, str, str]] = set()

    def add(relative: str, line_number: int, kind: str, matched: str) -> None:
        key = (relative, line_number, kind, matched)
        if key in seen:
            return
        seen.add(key)
        findings.append(DeveloperMachineFinding(relative, line_number, kind, matched))

    for path in paths:
        try:
            relative_path = path.relative_to(root)
        except ValueError:
            relative_path = path
        relative = relative_path.as_posix()
        if relative == _GUARD_RELATIVE:
            # The guard's own regex literals name the shapes it detects.
            continue
        if relative in _PUBLIC_REMOVED_PATHS:
            add(relative, 1, "removed private file", relative)
            continue
        text = _read_text(path)
        if text is None:
            continue
        for line_number, raw_line in enumerate(text.splitlines(), start=1):
            normalized = raw_line.replace("\\", "/")
            match = _WINDOWS_HOME_PATH_RE.search(normalized) or _MACOS_HOME_PATH_RE.search(normalized)
            if match:
                add(relative, line_number, "home path", match.group(0))
            match = _OLD_HANDLE_LINK_RE.search(raw_line)
            if match:
                add(relative, line_number, "old handle link", match.group(0))
            for removed in _PUBLIC_REMOVED_PATHS:
                if removed in normalized:
                    add(relative, line_number, "removed private path", removed)
                    break
    return findings


def public_content_check(
    paths: Iterable[Path] | None = None,
    *,
    root: Path = ROOT,
) -> int:
    """Exit 0 if the tracked public tree has none of the three public-content leaks."""
    try:
        files = list(paths) if paths is not None else _all_tracked_paths(root)
    except RuntimeError as exc:
        print(f"ERROR: {exc}")
        return 1
    findings = public_content_findings(files, root=root)
    if not findings:
        print("OK: public tree carries no local home paths, old repository-handle links or removed private paths")
        return 0
    print("ERROR: public tree carries local home paths, old repository-handle links or removed private paths:")
    for finding in findings[:50]:
        print(f"  - {finding.format()}")
    if len(findings) > 50:
        print(f"  ... and {len(findings) - 50} more")
    print("Remove or redact the content; keep private notes under docs/private/.")
    return 1


def private_tree_entries(paths: Iterable[Path], *, root: Path = ROOT) -> list[Path]:
    """Return tracked paths that sit under the gitignored ``docs/private/`` tree."""
    entries: list[Path] = []
    for path in paths:
        try:
            relative = path.relative_to(root)
        except ValueError:
            relative = path
        if relative.parts[:2] == ("docs", "private"):
            entries.append(relative)
    return entries


def private_tree_check(paths: Iterable[Path] | None = None, *, root: Path = ROOT) -> int:
    """Exit 0 if no file under docs/private/ is tracked, 1 otherwise."""
    try:
        files = list(paths) if paths is not None else _all_tracked_paths(root)
    except RuntimeError as exc:
        print(f"ERROR: {exc}")
        return 1
    entries = private_tree_entries(files, root=root)
    if not entries:
        print("OK: no tracked path under docs/private/")
        return 0
    print("ERROR: private files are tracked; docs/private/ must stay untracked:")
    for path in entries[:50]:
        print(f"  - {path.as_posix()}")
    print("Remove the private path from git and keep it under gitignored docs/private/.")
    return 1


def private_content_check(include_machine: bool = True) -> int:
    """Exit 0 if the public tree carries no private or machine content.

    This is the blocking CI gate (``--check-private``): it checks that
    ``docs/private/`` stays untracked, then runs the full public-tree scan and
    the developer-machine scan on tracked fixtures and evidence.
    """
    if private_tree_check() != 0:
        return 1
    if public_content_check() != 0:
        return 1
    if not include_machine:
        return 0
    return developer_machine_check()


def main() -> None:
    args = set(sys.argv[1:])
    if "--check-private" in args or not args:
        sys.exit(private_content_check())
    print("usage: python scripts/maintenance/private_content_guard.py --check-private")
    sys.exit(2)


if __name__ == "__main__":
    main()
