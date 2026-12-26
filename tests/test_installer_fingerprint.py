"""t-1712: the fingerprint follows the file a buyer gets.

The page's number must belong to the file the download address serves, not to a build that stayed
on a laptop. These tests drive the writer against a local fixture standing in for the release
file, so nothing here touches the network.

They load ``scripts/installer/write_fingerprint.py`` as a module and point its two paths (the
record and the pages) at a temporary directory, then exercise the three cases the brief names:
the writer writes the fixture's hash, ``--check`` fails when the page disagrees, and a page that
links the real address but prints a different file's hash fails.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
WRITER = REPO_ROOT / "scripts" / "installer" / "write_fingerprint.py"
LATEST_RELEASE_URL = "https://github.com/tancat-ai/tancat/releases/latest/download/TanCat-Setup.exe"


def _load_writer() -> Any:
    spec = importlib.util.spec_from_file_location("write_fingerprint_under_test", WRITER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses looks the module up by name
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Path, Path, Path]:
    """A page with a marked block, a record path, and a fixture standing in for the asset."""
    page = tmp_path / "install.html"
    page.write_text("<!-- fingerprint:start -->\n<p>old</p>\n<!-- fingerprint:end -->\n", encoding="utf-8")
    record = tmp_path / "artifact.json"
    fixture = tmp_path / "TanCat-Setup.exe"
    fixture.write_bytes(b"fixture standing in for the release file")

    module = _load_writer()
    monkeypatch.setattr(module, "ARTIFACT", record)
    monkeypatch.setattr(module, "PAGES", (module.Page(page, "text-slate-400 text-xs mt-2", "font-mono"),))
    monkeypatch.setattr(module, "project_version", lambda: "9.9.9")
    return module, page, record, fixture


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_writer_records_the_hash_of_the_file_it_is_given(sandbox: tuple[Any, Path, Path, Path]) -> None:
    module, page, record, fixture = sandbox

    assert module.main(["--setup", str(fixture)]) == 0

    record_data = json.loads(record.read_text(encoding="utf-8"))
    assert record_data["build"]["sha256"] == _digest(fixture)
    assert record_data["build"]["version"] == "9.9.9"
    assert _digest(fixture) in page.read_text(encoding="utf-8")


def test_check_passes_when_the_page_matches_and_fails_when_it_does_not(sandbox: tuple[Any, Path, Path, Path]) -> None:
    module, page, _record, fixture = sandbox
    module.main(["--setup", str(fixture)])

    assert module.check() == []

    page.write_text(page.read_text(encoding="utf-8").replace(_digest(fixture), "0" * 64), encoding="utf-8")
    problems = module.check()
    assert problems, "a page with the wrong hash passed"


def test_a_page_that_links_the_address_but_prints_another_files_hash_fails(
    sandbox: tuple[Any, Path, Path, Path],
) -> None:
    """The brief's case: right address, wrong number."""
    module, page, record, fixture = sandbox
    module.main(["--setup", str(fixture)])
    record_data = json.loads(record.read_text(encoding="utf-8"))
    record_data["release"] = {
        "state": "uploaded",
        "tag": "v9.9.9",
        "asset": "TanCat-Setup.exe",
        "url": LATEST_RELEASE_URL,
        "uploaded_at": "2026-12-10T00:00:00Z",
        "bytes": fixture.stat().st_size,
        "sha256": "1" * 64,
        "version": "9.9.9",
    }
    record.write_text(json.dumps(record_data), encoding="utf-8")
    page.write_text(
        "<!-- fingerprint:start -->\n"
        f'<p><a href="{LATEST_RELEASE_URL}">TanCat-Setup.exe</a> - version 9.9.9, SHA-256 '
        f"<code>{_digest(fixture)}</code></p>\n"
        "<!-- fingerprint:end -->\n",
        encoding="utf-8",
    )

    problems = module.check()

    assert any("served file's SHA-256" in problem for problem in problems), problems


def test_a_link_to_any_other_address_is_a_failure(sandbox: tuple[Any, Path, Path, Path]) -> None:
    module, page, _record, fixture = sandbox
    module.main(["--setup", str(fixture)])
    page.write_text(
        page.read_text(encoding="utf-8").replace(
            "<!-- fingerprint:end -->",
            '<p><a href="https://example.com/TanCat-Setup.exe">TanCat-Setup.exe</a></p><!-- fingerprint:end -->',
        ),
        encoding="utf-8",
    )

    problems = module.check()

    assert any("only permitted download address" in problem for problem in problems), problems


def test_a_newer_build_with_different_bytes_fails_the_check(sandbox: tuple[Any, Path, Path, Path]) -> None:
    """t-1714: the silent stale - a rebuild nobody published, while the page shows the upload.

    The page and the record would otherwise agree with each other and the wrong fingerprint would
    ship. A rebuild of the *same* bytes is not an error (it is the same file), so the bytes are
    compared as well as the times.
    """
    module, page, record, fixture = sandbox
    module.main(["--setup", str(fixture)])
    data = json.loads(record.read_text(encoding="utf-8"))
    data["release"] = {
        "state": "uploaded",
        "tag": "v9.9.9",
        "asset": "TanCat-Setup.exe",
        "url": LATEST_RELEASE_URL,
        "uploaded_at": "2020-01-01T00:00:00Z",
        "bytes": fixture.stat().st_size,
        "sha256": _digest(fixture),
        "version": "9.9.9",
    }
    record.write_text(json.dumps(data), encoding="utf-8")
    page.write_text(
        "<!-- fingerprint:start -->" + module.block(module.PAGES[0], data) + "<!-- fingerprint:end -->",
        encoding="utf-8",
    )

    assert module.check() == [], "the served record with a matching page should not fail"

    rebuilt = fixture.with_name("rebuilt.exe")
    rebuilt.write_bytes(b"a different build, made after the upload")
    problems = module.check(rebuilt)

    assert any("newer than the recorded upload" in problem for problem in problems), problems


def test_a_rebuild_of_the_same_bytes_is_not_a_failure(sandbox: tuple[Any, Path, Path, Path]) -> None:
    """Deterministic builds make this the common case; it must not fail."""
    module, page, record, fixture = sandbox
    module.main(["--setup", str(fixture)])
    data = json.loads(record.read_text(encoding="utf-8"))
    data["release"] = {
        "state": "uploaded",
        "tag": "v9.9.9",
        "asset": "TanCat-Setup.exe",
        "url": LATEST_RELEASE_URL,
        "uploaded_at": "2020-01-01T00:00:00Z",
        "bytes": fixture.stat().st_size,
        "sha256": _digest(fixture),
        "version": "9.9.9",
    }
    record.write_text(json.dumps(data), encoding="utf-8")
    page.write_text(
        "<!-- fingerprint:start -->" + module.block(module.PAGES[0], data) + "<!-- fingerprint:end -->",
        encoding="utf-8",
    )

    assert module.check(fixture) == []


def test_from_release_keeps_the_recorded_build_and_only_moves_the_release(
    sandbox: tuple[Any, Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """j-0437: --from-release re-reads the served file; it must not re-hash a stale local build.

    The real checkout's dist/TanCat-Setup.exe was an older build, and running --from-release
    wrote its hash into the build block of a 0.1.3 record.
    """
    module, page, record, fixture = sandbox
    assert module.main(["--setup", str(fixture)]) == 0
    before = json.loads(record.read_text(encoding="utf-8"))["build"]

    served = {
        "state": "uploaded",
        "tag": "v9.9.9",
        "asset": "TanCat-Setup.exe",
        "url": LATEST_RELEASE_URL,
        "uploaded_at": "2026-12-15T18:02:04Z",
        "bytes": 3,
        "sha256": "a" * 64,
        "version": "9.9.9",
    }
    monkeypatch.setattr(module, "release_facts", lambda: served)
    monkeypatch.setattr(module, "DEFAULT_SETUP", fixture)  # a local build exists, and differs

    assert module.main(["--from-release"]) == 0

    after = json.loads(record.read_text(encoding="utf-8"))
    assert after["build"] == before, "the build block moved on a --from-release run"
    assert after["release"]["tag"] == "v9.9.9"
    assert after["release"]["uploaded_at"] == "2026-12-15T18:02:04Z"


def test_a_version_bump_without_a_build_drops_the_old_version_from_the_page(
    sandbox: tuple[Any, Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Release prep: 1.0.0 has no setup file yet, so the old uploaded 0.1.3 cannot stay on the page."""
    module, page, record, fixture = sandbox
    old = {
        "state": "uploaded",
        "tag": "v0.1.3",
        "asset": module.ASSET_NAME,
        "url": module.DOWNLOAD_URL,
        "uploaded_at": "2026-12-15T18:02:04Z",
        "bytes": len(fixture.read_bytes()),
        "sha256": _digest(fixture),
        "version": "0.1.3",
    }
    record.write_text(
        json.dumps({"build": {"state": "not-built", "version": "0.1.3"}, "release": old}), encoding="utf-8"
    )
    monkeypatch.setattr(module, "DEFAULT_SETUP", record.parent / "no-local-dist.exe")

    assert module.main([]) == 0

    saved = json.loads(record.read_text(encoding="utf-8"))
    assert saved["build"] == {"state": "not-built", "version": "9.9.9"}
    assert saved["release"] == {"state": "not-uploaded", "version": "9.9.9"}
    block = page.read_text(encoding="utf-8")
    assert "not published yet" in block and "version 9.9.9" in block
    assert "0.1.3" not in block and _digest(fixture) not in block
    assert module.check() == []


def test_check_cli_fails_a_wrong_committed_page_without_a_local_build(
    sandbox: tuple[Any, Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """d-0228: `--check` is the CI guard and compares page block vs artifact.json.

    A well-formed wrong hash on the page must fail with exit 1 even when there is
    no dist/TanCat-Setup.exe on the machine.
    """
    module, page, record, fixture = sandbox
    monkeypatch.setattr(module, "DEFAULT_SETUP", record.parent / "no-local-dist.exe")
    assert module.main(["--setup", str(fixture)]) == 0
    assert module.main(["--check"]) == 0

    page.write_text(page.read_text(encoding="utf-8").replace(_digest(fixture), "2" * 64), encoding="utf-8")
    assert module.main(["--check"]) == 1
