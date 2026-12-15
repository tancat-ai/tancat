#!/usr/bin/env python3
"""Publish the landing site from an explicit manifest (q-0438, t-1821).

`landing/` **is** the site root, so anything that sits in it used to become public: the deploy
step was ``cp -r landing/. _site/`` with no exclusions, and an internal file reached the site
twice that way. This script replaces the folder copy with a list.

`landing/site.manifest.json` names every path that may be published. The script

* refuses, **by name**, any file under ``landing/`` that the manifest does not list;
* refuses any manifest entry that is missing from disk (a stale list hides a broken page);
* copies only the listed files, preserving their paths, into the destination;
* never copies the manifest itself - it is the list, not content.

Refusal is a non-zero exit with the names in the message. That is the point: the deploy step
fails closed and says which file caused it, instead of publishing quietly.

Usage::

    python3 scripts/maintenance/publish_site.py --dest _site          # stage
    python3 scripts/maintenance/publish_site.py --check               # survey only, copy nothing
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
LANDING = REPO_ROOT / "landing"
MANIFEST_NAME = "site.manifest.json"

#: Directories never treated as publishable content (a Python cache from a local tool run).
SKIP_DIRS = frozenset({"__pycache__"})


class ManifestError(RuntimeError):
    """The manifest itself is unusable (missing, not JSON, wrong shape)."""


def load_manifest(manifest: Path) -> list[str]:
    """Return the normalised list of publishable paths, or raise :class:`ManifestError`."""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ManifestError(f"the publish manifest is missing: {manifest}") from exc
    except ValueError as exc:
        raise ManifestError(f"the publish manifest is not valid JSON: {manifest}: {exc}") from exc
    entries = data.get("publish") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ManifestError(f'the publish manifest has no "publish" list: {manifest}')
    cleaned: list[str] = []
    for raw in entries:
        if not isinstance(raw, str) or not raw.strip():
            raise ManifestError(f"the publish manifest has a non-string entry: {raw!r}")
        path = raw.strip().replace("\\", "/").lstrip("./")
        if path in ("", MANIFEST_NAME):
            raise ManifestError(f"the publish manifest must not list {raw!r}")
        cleaned.append(path)
    return sorted(set(cleaned))


@dataclass
class Survey:
    """What the manifest allows, what it does not know about, and what it names but cannot find."""

    allowed: list[str] = field(default_factory=list)
    unlisted: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.unlisted and not self.missing


def survey(source: Path = LANDING, manifest: Path | None = None) -> Survey:
    """Compare the folder with its manifest. Reads only; never writes."""
    manifest = manifest or source / MANIFEST_NAME
    allowed = load_manifest(manifest)
    listed = set(allowed)

    present: set[str] = set()
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(source).as_posix()
        if relative == MANIFEST_NAME or SKIP_DIRS & set(path.parts):
            continue
        present.add(relative)

    return Survey(
        allowed=allowed,
        unlisted=sorted(present - listed),
        missing=sorted(listed - present),
    )


def refusal_message(report: Survey, source: Path) -> str:
    """The one message a person reads when the publish is refused, naming every file."""
    lines = ["refusing to publish the site:"]
    if report.unlisted:
        lines.append(f"  {len(report.unlisted)} file(s) are in {source.name}/ but not named in its manifest:")
        lines.extend(f"    {name}" for name in report.unlisted)
        lines.append("  Add a file to the manifest only if a visitor may read it.")
    if report.missing:
        lines.append(f"  {len(report.missing)} manifest entry/entries do not exist on disk:")
        lines.extend(f"    {name}" for name in report.missing)
        lines.append("  Remove a stale entry, or restore the file it names.")
    return "\n".join(lines)


def stage(source: Path = LANDING, dest: Path = REPO_ROOT / "_site", *, check: bool = False) -> Survey:
    """Copy the manifest's files from *source* to *dest*, or raise ``SystemExit`` explaining why not.

    *check* surveys without copying - the same decision, none of the files.
    """
    report = survey(source)
    if not report.ok:
        print(refusal_message(report, source), file=sys.stderr)
        raise SystemExit(1)
    if check:
        print(f"ok: {len(report.allowed)} file(s) named in {source.name}/{MANIFEST_NAME}, all present")
        return report
    dest.mkdir(parents=True, exist_ok=True)
    for relative in report.allowed:
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, target)
    print(f"staged {len(report.allowed)} file(s) from {source.name}/ into {dest}")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="publish_site",
        description="Stage landing/ for publication from landing/site.manifest.json, refusing anything unlisted.",
    )
    parser.add_argument("--source", default=str(LANDING), help="the folder that is the site root (default: landing/)")
    parser.add_argument("--dest", default=str(REPO_ROOT / "_site"), help="where to stage (default: _site/)")
    parser.add_argument("--check", action="store_true", help="survey and report; copy nothing")
    args = parser.parse_args(argv)
    try:
        stage(Path(args.source), Path(args.dest), check=args.check)
    except ManifestError as exc:
        print(f"refusing to publish the site: {exc}", file=sys.stderr)
        return 1
    except SystemExit as exc:  # stage() already printed the refusal
        return int(exc.code or 1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
