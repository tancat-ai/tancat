"""Write the installer's fingerprint into the pages that offer it (d-0208, t-1684).

The install page promised a SHA-256 "printed beside the download" and printed none: the wrong
value had been removed and nothing replaced it. A page that promises a number and shows none
is worse than one that says the build is not published yet, so the value comes from the built
file, never from a person typing it.

The pages carry a marked block:

    <!-- fingerprint:start -->
    ...
    <!-- fingerprint:end -->

and this rewrites everything between the markers:

* with a built setup file - the version, the size and its SHA-256, read from the file;
* without one - "Build not published yet", and the sentence that says the value appears when
  the file is published.

Run it after a build:

    uv run python scripts/installer/write_fingerprint.py            # reads dist/TanCat-Setup.exe
    uv run python scripts/installer/write_fingerprint.py --check    # verify, change nothing

``--check`` exits 1 when a page has no block, or when a published value does not match the
artefact it names (only checked when that artefact exists on this machine).
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SETUP = REPO_ROOT / "dist" / "TanCat-Setup.exe"
PAGES = (
    REPO_ROOT / "landing" / "install.html",
    REPO_ROOT / "docs" / "implementation" / "tancat-pro-install-and-licence.html",
)

START = "<!-- fingerprint:start -->"
END = "<!-- fingerprint:end -->"
NOT_PUBLISHED = (
    "Build not published yet. The SHA-256 of the published download appears here, with the file, the moment it exists."
)
HASH_RE = re.compile(r"\b[0-9A-Fa-f]{64}\b")


def fingerprint(setup: Path) -> tuple[str, int]:
    """Return (sha256 hex, bytes) for the built setup program."""
    data = setup.read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


def block_for(setup: Path | None) -> str:
    """The HTML (or PDF-source) between the markers, for a built file or for none."""
    if setup is None or not setup.is_file():
        return f"\n<p>{NOT_PUBLISHED}</p>\n"
    digest, size = fingerprint(setup)
    mib = f"{size / (1024 * 1024):.1f} MB"
    return (
        f"\n<p><strong>This build.</strong> <code>TanCat-Setup.exe</code>, {mib}, "
        f'SHA-256 <code class="fingerprint">{digest}</code>. Check it with the command below; '
        "if your download does not match, do not run it: write to hello@tancat.dev.</p>\n"
    )


def rewrite(path: Path, block: str) -> bool:
    """Replace the marked block. Returns True when the file changed."""
    text = path.read_text(encoding="utf-8")
    start = text.find(START)
    end = text.find(END)
    if start == -1 or end == -1 or end < start:
        raise SystemExit(f"{path.name} has no fingerprint block ({START} ... {END})")
    updated = text[: start + len(START)] + block + text[end:]
    if updated == text:
        return False
    path.write_text(updated, encoding="utf-8")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the installer's SHA-256 into the pages.")
    parser.add_argument("--setup", type=Path, default=DEFAULT_SETUP, help="The built setup program.")
    parser.add_argument("--check", action="store_true", help="Verify the pages, change nothing.")
    args = parser.parse_args(argv)

    setup = args.setup if args.setup.is_file() else None
    expected = block_for(setup)
    problems: list[str] = []

    for page in PAGES:
        if not page.is_file():
            problems.append(f"{page} is missing")
            continue
        if args.check:
            text = page.read_text(encoding="utf-8")
            if START not in text or END not in text:
                problems.append(f"{page.name} has no fingerprint block")
                continue
            found = text[text.find(START) : text.find(END)]
            if setup is not None:
                digest = fingerprint(setup)[0]
                if digest not in HASH_RE.findall(found.upper()) and digest.upper() not in found.upper():
                    problems.append(
                        f"{page.name} does not carry the built file's SHA-256 ({digest}); "
                        "run this script without --check"
                    )
            elif HASH_RE.search(found):
                problems.append(
                    f"{page.name} carries a SHA-256 but no setup program exists at {args.setup}; "
                    "build it, or run this script to show 'not published yet'"
                )
        else:
            changed = rewrite(page, expected)
            print(f"{page.name}: {'updated' if changed else 'already current'}")

    if problems:
        for problem in problems:
            print(f"FAIL: {problem}", file=sys.stderr)
        return 1
    if args.check:
        print("OK: the pages carry the fingerprint of the file they offer")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
