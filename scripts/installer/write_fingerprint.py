"""Write the installer's fingerprint into the pages that offer it (d-0208, t-1684, t-1688).

The install page promised a SHA-256 "printed beside the download" and printed none. The value
now comes from the built file, never from a person typing it, and the sentence beside it names
the file rather than a link - there is no download link on either page yet, and the text has to
stay true when one is added.

Each page carries a marked block:

    <!-- fingerprint:start -->
    ...
    <!-- fingerprint:end -->

and this rewrites everything between the markers, in each page's own classes:

* with a built setup file - the name, the version, the build date, the size and its SHA-256,
  read from the file (the version from the file's own metadata, the date from its timestamp);
* without one - "Build not published yet", and the sentence that says the value appears when
  the file exists.

It also records the same facts in ``scripts/installer/artifact.json``, which is what lets a test
in CI compare the committed page against the artefact the repository says it has.

Run it after a build:

    uv run python scripts/installer/write_fingerprint.py            # reads dist/TanCat-Setup.exe
    uv run python scripts/installer/write_fingerprint.py --check    # verify, change nothing

``--check`` exits 1 when a page has no block, when the page disagrees with ``artifact.json``, or
when either disagrees with the artefact on this machine (only checked when it exists).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SETUP = REPO_ROOT / "dist" / "TanCat-Setup.exe"
ARTIFACT = REPO_ROOT / "scripts" / "installer" / "artifact.json"

START = "<!-- fingerprint:start -->"
END = "<!-- fingerprint:end -->"
NOT_PUBLISHED = (
    "Build not published yet. The SHA-256 of the setup program appears here, with the file, the moment it exists."
)
HASH_RE = re.compile(r"\b[0-9A-Fa-f]{64}\b")
VERSION_RE = re.compile(r'^version\s*=\s*"([^"]+)"', re.MULTILINE)


@dataclass(frozen=True)
class Page:
    """One page that offers the file, with the classes its surrounding text uses."""

    path: Path
    paragraph_class: str
    code_class: str


PAGES = (
    Page(
        path=REPO_ROOT / "landing" / "install.html",
        paragraph_class="text-slate-400 text-xs mt-2",
        code_class="text-amber-300 font-mono",
    ),
    Page(
        path=REPO_ROOT / "docs" / "implementation" / "tancat-pro-install-and-licence.html",
        paragraph_class="",
        code_class="",
    ),
)


def project_version() -> str:
    """The version the build stamps, read from the one place that owns it."""
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = VERSION_RE.search(text)
    return match.group(1) if match else "unknown"


def describe(setup: Path | None) -> dict[str, object]:
    """The facts the pages and artifact.json are written from."""
    if setup is None or not setup.is_file():
        return {"state": "not-built", "version": project_version()}
    data = setup.read_bytes()
    stamp = datetime.fromtimestamp(setup.stat().st_mtime, tz=UTC)
    return {
        "state": "built",
        "asset": setup.name,
        "version": project_version(),
        "built": stamp.strftime("%Y-%m-%d"),
        "built_human": stamp.strftime("%-d %B %Y")
        if sys.platform != "win32"
        else stamp.strftime("%d %B %Y").lstrip("0"),
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def block(page: Page, facts: dict[str, object]) -> str:
    """The HTML between the markers, in this page's classes."""
    paragraph = f' class="{page.paragraph_class}"' if page.paragraph_class else ""
    code = f' class="{page.code_class}"' if page.code_class else ""
    fingerprint = f' class="{page.code_class} fingerprint"' if page.code_class else ' class="fingerprint"'
    if facts["state"] != "built":
        return f"\n<p{paragraph}>{NOT_PUBLISHED}</p>\n"
    size = f"{int(facts['bytes']) / (1024 * 1024):.1f} MB"
    return (
        f"\n<p{paragraph}><strong>This build.</strong> "
        f"<code{code}>{facts['asset']}</code>, version {facts['version']}, built {facts['built_human']}, "
        f"{size}, SHA-256 <code{fingerprint}>{facts['sha256']}</code>. "
        "Compare that with the hash of the file you have; if it does not match, do not run it: "
        "write to hello@tancat.dev.</p>\n"
    )


def rewrite(page: Page, content: str) -> bool:
    """Replace the marked block. Returns True when the file changed."""
    text = page.path.read_text(encoding="utf-8")
    start = text.find(START)
    end = text.find(END)
    if start == -1 or end == -1 or end < start:
        raise SystemExit(f"{page.path.name} has no fingerprint block ({START} ... {END})")
    updated = text[: start + len(START)] + content + text[end:]
    if updated == text:
        return False
    page.path.write_text(updated, encoding="utf-8")
    return True


def write_artifact(facts: dict[str, object]) -> None:
    """Record the build facts beside the script, so CI can compare a page against them."""
    payload = dict(facts)
    payload["note"] = (
        "Generated by scripts/installer/write_fingerprint.py from the built setup program. "
        "Do not edit by hand: rerun the writer after a build."
    )
    ARTIFACT.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def check(facts: dict[str, object]) -> list[str]:
    """Return the problems with the committed pages and manifest, empty when all agree."""
    problems: list[str] = []
    recorded: dict[str, object] = {}
    if ARTIFACT.is_file():
        recorded = json.loads(ARTIFACT.read_text(encoding="utf-8"))
        if recorded.get("state") == "built" and facts["state"] == "built":
            if recorded.get("sha256") != facts["sha256"]:
                problems.append(
                    "scripts/installer/artifact.json records a different SHA-256 from the artefact on "
                    f"this machine ({recorded.get('sha256')} vs {facts['sha256']}); rerun the writer"
                )
    for page in PAGES:
        text = page.path.read_text(encoding="utf-8")
        if START not in text or END not in text:
            problems.append(f"{page.path.name} has no fingerprint block")
            continue
        found = text[text.index(START) : text.index(END)]
        if recorded.get("state") == "built":
            for field in ("sha256", "version", "built_human"):
                value = str(recorded.get(field, ""))
                if value and value not in found:
                    problems.append(
                        f"{page.path.name} does not carry artifact.json's {field} ({value}); "
                        "rerun scripts/installer/write_fingerprint.py"
                    )
        elif not HASH_RE.search(found) and "not published yet" not in found:
            problems.append(f"{page.path.name} neither prints a fingerprint nor says the build is unpublished")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the installer's fingerprint into the pages.")
    parser.add_argument("--setup", type=Path, default=DEFAULT_SETUP, help="The built setup program.")
    parser.add_argument("--check", action="store_true", help="Verify the pages, change nothing.")
    args = parser.parse_args(argv)

    setup = args.setup if args.setup.is_file() else None
    facts = describe(setup)

    if args.check:
        problems = check(facts)
        if not setup:
            print(f"note: no built setup program at {args.setup}; checking the pages against artifact.json")
        for problem in problems:
            print(f"FAIL: {problem}", file=sys.stderr)
        if problems:
            return 1
        print("OK: the pages and artifact.json agree with the file they describe")
        return 0

    for page in PAGES:
        changed = rewrite(page, block(page, facts))
        print(f"{page.path.name}: {'updated' if changed else 'already current'}")
    write_artifact(facts)
    if facts["state"] == "built":
        print(f"artifact.json: {facts['version']} {facts['built']} {facts['sha256']}")
    else:
        print("artifact.json: no built artefact; the pages say the build is not published yet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
