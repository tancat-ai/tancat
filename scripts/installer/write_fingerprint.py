"""Write the installer's download line and fingerprint into the pages that offer it.

History, because this file has been rewritten twice for a reason:
d-0208 - the page promised a SHA-256 "printed beside the download" and printed none.
t-1688 - the replacement sentence named a download link that did not exist.
t-1712 - the download now exists as a GitHub release asset, so the page carries the fixed
latest-release address and the fingerprint of the file that address serves.

The rule that survives all three: the number on the page belongs to the file a buyer gets, and
nobody types it. Two modes:

* ``--from-build`` (default) - hash ``dist/TanCat-Setup.exe`` and record the build facts.
* ``--from-release`` - download the asset from the latest-release address, hash what came back
  and record the release facts. This is the one that matters after an upload: the page then
  carries the served file's hash, not a build that stayed on a laptop.

Both write ``scripts/installer/artifact.json`` with two named states, and both rewrite the marked
block in ``landing/install.html`` and the PDF source. ``--check`` verifies the pages against that
record and never touches the network, so it runs in CI.

    uv run python scripts/installer/write_fingerprint.py                    # from the local build
    uv run python scripts/installer/write_fingerprint.py --from-release     # from the served file
    uv run python scripts/installer/write_fingerprint.py --check            # verify, offline
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SETUP = REPO_ROOT / "dist" / "TanCat-Setup.exe"
ARTIFACT = REPO_ROOT / "scripts" / "installer" / "artifact.json"

#: The one address the page may ever link. The asset name never carries a version, so this
#: resolves to the newest release that has the file and the page never changes per release.
ASSET_NAME = "TanCat-Setup.exe"
DOWNLOAD_URL = f"https://github.com/tancat-ai/tancat/releases/latest/download/{ASSET_NAME}"
RELEASES_API = "https://api.github.com/repos/tancat-ai/tancat/releases/latest"

START = "<!-- fingerprint:start -->"
END = "<!-- fingerprint:end -->"
NOT_PUBLISHED = (
    "Build not published yet for version {version}. "
    "The SHA-256 of the setup program appears here, with the file, the moment it exists."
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


def _human(stamp: datetime) -> str:
    day = stamp.strftime("%d %B %Y").lstrip("0")
    return day


def build_facts(setup: Path | None) -> dict[str, Any]:
    """What the local build is, or that there is none."""
    if setup is None or not setup.is_file():
        return {"state": "not-built", "version": project_version()}
    data = setup.read_bytes()
    stamp = datetime.fromtimestamp(setup.stat().st_mtime, tz=UTC)
    return {
        "state": "built",
        "asset": setup.name,
        "version": project_version(),
        "built": stamp.strftime("%Y-%m-%d"),
        "built_human": _human(stamp),
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def release_facts() -> dict[str, Any]:
    """Download the asset the page links and hash what came back.

    Read-only: one GET to the release API for the tag and the upload time, one GET for the file.
    Nothing is uploaded here.
    """
    request = urllib.request.Request(RELEASES_API, headers={"User-Agent": "tancat-fingerprint"})
    with urllib.request.urlopen(request, timeout=60) as response:
        release = json.load(response)
    asset = next((a for a in release.get("assets", []) if a.get("name") == ASSET_NAME), None)
    if asset is None:
        return {"state": "not-uploaded", "version": project_version()}
    download = urllib.request.Request(DOWNLOAD_URL, headers={"User-Agent": "tancat-fingerprint"})
    with urllib.request.urlopen(download, timeout=180) as response:
        data = response.read()
    return {
        "state": "uploaded",
        "tag": release.get("tag_name", ""),
        "asset": ASSET_NAME,
        "url": DOWNLOAD_URL,
        "uploaded_at": asset.get("created_at") or asset.get("updated_at") or "",
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "version": project_version(),
    }


def block(page: Page, facts: dict[str, Any]) -> str:
    """The HTML between the markers, in this page's classes."""
    paragraph = f' class="{page.paragraph_class}"' if page.paragraph_class else ""
    code = f' class="{page.code_class}"' if page.code_class else ""
    fingerprint = f' class="{page.code_class} fingerprint"' if page.code_class else ' class="fingerprint"'
    build = facts.get("build", {}) if isinstance(facts.get("build"), dict) else {}
    release = facts.get("release", {}) if isinstance(facts.get("release"), dict) else {}

    if release.get("state") == "uploaded":
        size = f"{int(release['bytes']) / (1024 * 1024):.1f} MB"
        published = str(release.get("uploaded_at", ""))[:10]
        return (
            f"\n<p{paragraph}><strong>Download.</strong> "
            f'<a class="{page.code_class} hover:underline" href="{DOWNLOAD_URL}" '
            f'rel="noopener noreferrer">{ASSET_NAME}</a> - version {release.get("version", "")}, '
            f"published {published}, {size}. Its SHA-256 is "
            f"<code{fingerprint}>{release['sha256']}</code>. That is the hash of the file the "
            "download above serves.</p>\n"
        )
    if build.get("state") == "built":
        size = f"{int(build['bytes']) / (1024 * 1024):.1f} MB"
        return (
            f"\n<p{paragraph}><strong>This build.</strong> "
            f"<code{code}>{ASSET_NAME}</code>, version {build.get('version', '')}, built "
            f"{build.get('built_human', '')}, {size}, SHA-256 "
            f"<code{fingerprint}>{build['sha256']}</code>. It is not published yet: this page will "
            "carry the download link and the served file's hash once the release has the file.</p>\n"
        )
    version = str(build.get("version") or release.get("version") or project_version())
    return f"\n<p{paragraph}>{NOT_PUBLISHED.format(version=version)}</p>\n"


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


def write_artifact(record: dict[str, Any]) -> None:
    """Record both states beside the script, so CI can compare a page against them."""
    payload = dict(record)
    payload["note"] = (
        "Generated by scripts/installer/write_fingerprint.py. 'build' is the local artefact; "
        "'release' is the file the download address serves, hashed after upload. Do not edit by "
        "hand: rerun the writer."
    )
    ARTIFACT.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def load_artifact() -> dict[str, Any]:
    if not ARTIFACT.is_file():
        return {}
    return json.loads(ARTIFACT.read_text(encoding="utf-8"))


def check(setup: Path | None = None) -> list[str]:
    """Return the problems with the committed pages and record, empty when all agree.

    Offline. When an artefact exists it also catches the silent stale (t-1714): a build made after
    the recorded upload, with different bytes, while the pages still show the upload. Both would
    agree with each other and the bad fingerprint would ship. A rebuild of the same bytes is not
    an error - it is the same file - so the bytes are compared, not just the times.
    """
    problems: list[str] = []
    record = load_artifact()
    if not record:
        return ["scripts/installer/artifact.json is missing; run the writer"]
    build = record.get("build", {}) if isinstance(record.get("build"), dict) else {}
    release = record.get("release", {}) if isinstance(record.get("release"), dict) else {}
    if setup is not None and setup.is_file() and release.get("state") == "uploaded":
        uploaded_raw = str(release.get("uploaded_at") or "")
        try:
            uploaded = datetime.fromisoformat(uploaded_raw.replace("Z", "+00:00"))
        except ValueError:
            uploaded = None
        if uploaded is not None:
            built_at = datetime.fromtimestamp(setup.stat().st_mtime, tz=UTC)
            built_hash = hashlib.sha256(setup.read_bytes()).hexdigest()
            if built_at > uploaded and built_hash != str(release.get("sha256", "")):
                problems.append(
                    "this build is newer than the recorded upload - run --from-release "
                    f"(build {built_hash[:12]}..., served {str(release.get('sha256', ''))[:12]}...)"
                )
    expected_hash = str(release.get("sha256") or build.get("sha256") or "")
    expected_version = str(release.get("version") or build.get("version") or "")

    for page in PAGES:
        text = page.path.read_text(encoding="utf-8")
        if START not in text or END not in text:
            problems.append(f"{page.path.name} has no fingerprint block")
            continue
        found = text[text.index(START) : text.index(END)]
        errors = re.findall(r'href="([^"]+)"', text)
        for href in errors:
            if ASSET_NAME in href and href != DOWNLOAD_URL:
                problems.append(f"{page.path.name} links {href}; the only permitted download address is {DOWNLOAD_URL}")
        if release.get("state") == "uploaded":
            if DOWNLOAD_URL not in found:
                problems.append(f"{page.path.name} does not carry the latest-release download link")
            if expected_hash and expected_hash not in found:
                problems.append(f"{page.path.name} does not carry the served file's SHA-256 ({expected_hash})")
            if expected_version and expected_version not in found:
                problems.append(f"{page.path.name} does not carry the released version ({expected_version})")
        elif build.get("state") == "built":
            if expected_hash and expected_hash not in found:
                problems.append(f"{page.path.name} does not carry the built file's SHA-256 ({expected_hash})")
            if expected_version and expected_version not in found:
                problems.append(f"{page.path.name} does not carry the build's version ({expected_version})")
            if ASSET_NAME in found and DOWNLOAD_URL in found:
                problems.append(f"{page.path.name} links the download but no release carries the file")
        elif not HASH_RE.search(found) and "not published yet" not in found:
            problems.append(f"{page.path.name} neither prints a fingerprint nor says the build is unpublished")
        elif expected_version and expected_version not in found:
            problems.append(f"{page.path.name} does not carry the unpublished version ({expected_version})")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the installer download line and fingerprint.")
    parser.add_argument(
        "--setup",
        type=Path,
        default=None,
        help="The built setup program (default: dist/TanCat-Setup.exe for a build run).",
    )
    parser.add_argument("--from-release", action="store_true", help="Hash the served release asset.")
    parser.add_argument("--check", action="store_true", help="Verify the pages, change nothing.")
    args = parser.parse_args(argv)

    explicit_setup = args.setup
    args.setup = explicit_setup if explicit_setup is not None else DEFAULT_SETUP

    if args.check:
        problems = check(args.setup if args.setup.is_file() else None)
        for problem in problems:
            print(f"FAIL: {problem}", file=sys.stderr)
        if problems:
            return 1
        print("OK: the pages and artifact.json agree with the file they describe")
        return 0

    # j-0437: --from-release is about the file the download address serves, so it must not
    # overwrite the recorded BUILD with whatever stale dist/TanCat-Setup.exe happens to sit in the
    # checkout (it did once: an older build, hashed into a 0.1.3 record). The build is re-hashed
    # only for a build run, or when --setup names the file explicitly.
    if explicit_setup is not None:
        setup = explicit_setup if explicit_setup.is_file() else None
        build = build_facts(setup)
    elif args.from_release:
        recorded_build = load_artifact().get("build")
        default_setup = DEFAULT_SETUP if DEFAULT_SETUP.is_file() else None
        build = recorded_build if isinstance(recorded_build, dict) else build_facts(default_setup)
    else:
        setup = args.setup if args.setup.is_file() else None
        build = build_facts(setup)
    record: dict[str, Any] = {"build": build}
    current_version = project_version()
    try:
        record["release"] = release_facts() if args.from_release else load_artifact().get("release")
    except (urllib.error.URLError, TimeoutError) as exc:
        print(f"note: could not read the release ({exc}); keeping the recorded release facts")
        record["release"] = load_artifact().get("release")
    release_record = record.get("release")
    if not isinstance(release_record, dict) or (
        release_record.get("state") == "uploaded" and str(release_record.get("version") or "") != current_version
    ):
        # A release record belongs to the version it uploaded; a version bump with no
        # matching upload is not published yet, so the old version must not stay on the page.
        record["release"] = {"state": "not-uploaded", "version": current_version}

    for page in PAGES:
        changed = rewrite(page, block(page, record))
        print(f"{page.path.name}: {'updated' if changed else 'already current'}")
    write_artifact(record)
    release = record["release"]
    build = record["build"]
    if isinstance(release, dict) and release.get("state") == "uploaded":
        print(f"release.json: {release.get('tag')} {release.get('sha256')} ({release.get('bytes')} bytes)")
    elif isinstance(build, dict) and build.get("state") == "built":
        print(f"artifact.json: build only, {build.get('version')} {build.get('sha256')}")
    else:
        print("artifact.json: nothing built; the pages say the build is not published yet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
