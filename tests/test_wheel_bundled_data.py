"""j-0585: the built wheel carries the bundled RAG data and seeds from it.

The installed wheel used to contain only ``src/`` and ``cli/``, so a fresh
install had no ``scripts/eval/dataset/eval-*.json`` and no
``docs/rag_corpus/playwright/*.md``. Settings then read "Bundled examples
included with TanCat: 0" and first-run seeding found nothing. These tests
inspect the built artefact and run the installed wheel in a clean temp venv
with temp data/home roots.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path, PurePosixPath

import pytest

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "scripts" / "eval" / "dataset"
DOCS = ROOT / "docs" / "rag_corpus" / "playwright"


@pytest.fixture(scope="module")
def built_wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the wheel once for the packaging assertions in this module."""
    found = shutil.which("uv")
    if not found:
        pytest.skip("uv is not installed here, so no wheel can be built")
    uv = str(found)
    out = tmp_path_factory.mktemp("wheel")
    result = subprocess.run(
        [uv, "build", "--wheel", "--out-dir", str(out)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-2000:]
    wheels = sorted(out.glob("*.whl"))
    assert len(wheels) == 1, wheels
    return wheels[0]


def _docker_ignored(relpath: str, patterns: list[str]) -> bool:
    """Evaluate the .dockerignore patterns for one context-relative file.

    Docker applies the rules in order, with a later ``!`` rule overriding an
    earlier match; a pattern that names a directory excludes its descendants.
    """
    path = PurePosixPath(relpath)
    candidates = [path.as_posix(), *(parent.as_posix() for parent in path.parents if parent.as_posix() != ".")]
    ignored = False
    for raw in patterns:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        if negated:
            line = line[1:].strip()
        line = line.strip("/")
        if not line:
            continue
        if any(fnmatch.fnmatchcase(candidate, line) for candidate in candidates):
            ignored = not negated
    return ignored


def test_the_docker_context_keeps_every_hatch_force_include_path() -> None:
    """B1 on PR #418: .dockerignore must not hide files hatchling force-includes.

    Docker builds run ``uv sync`` in the copied context, which builds this
    project; excluding a force-include path fails the build with
    ``Forced include not found``. Keep the bundled corpus while other docs stay
    out of the context.
    """
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    force_include = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    patterns = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()

    required: list[str] = []
    for source in force_include:
        source_path = ROOT / source
        if source_path.is_dir():
            required.extend(
                path.relative_to(ROOT).as_posix() for path in sorted(source_path.rglob("*")) if path.is_file()
            )
        else:
            required.append(source)
    assert "docs/rag_corpus/playwright/01-locators.md" in required
    assert "scripts/eval/dataset/eval-001_saucedemo_login_checkout.json" in required

    missing = [relpath for relpath in required if _docker_ignored(relpath, patterns)]
    assert not missing, f"Docker build context excludes hatchling force-include files: {missing}"
    assert _docker_ignored("docs/user/guides/install.md", patterns)
    assert _docker_ignored("docs/rag_corpus/sample_docs/sample_underwriting_guide.md", patterns)
    assert _docker_ignored("tests/test_wheel_bundled_data.py", patterns)


def test_the_built_wheel_carries_the_licence_and_notice(built_wheel: Path) -> None:
    with zipfile.ZipFile(built_wheel) as archive:
        names = set(archive.namelist())
        metadata_name = next(name for name in names if name.endswith(".dist-info/METADATA"))
        metadata = archive.read(metadata_name).decode("utf-8")
        license_name = next((name for name in names if name.endswith("/licenses/LICENSE")), "")
        notice_name = next((name for name in names if name.endswith("/licenses/NOTICE")), "")
        license_bytes = archive.read(license_name) if license_name else b""
        notice_bytes = archive.read(notice_name) if notice_name else b""
    assert license_name, "wheel is missing LICENSE"
    assert notice_name, "wheel is missing NOTICE"
    assert license_bytes == (ROOT / "LICENSE").read_bytes(), "wheel LICENSE differs from the repository LICENSE"
    assert notice_bytes == (ROOT / "NOTICE").read_bytes(), "wheel NOTICE differs from the repository NOTICE"
    assert "License-File: LICENSE" in metadata
    assert "License-File: NOTICE" in metadata


def test_the_built_wheel_metadata_readme_has_only_absolute_links(built_wheel: Path) -> None:
    marker = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
    reference = re.compile(r"^\s*\[[^\]]+\]:\s*(\S+)", re.MULTILINE)
    with zipfile.ZipFile(built_wheel) as archive:
        metadata_name = next(name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
        metadata = archive.read(metadata_name).decode("utf-8").replace("\r\n", "\n")
    body = metadata.split("\n\n", 1)[1]
    targets = [*marker.findall(body), *reference.findall(body)]
    assert targets, "wheel METADATA description has no markdown links or images"
    relative = [target for target in targets if not re.match(r"^https?://", target)]
    assert relative == [], f"wheel METADATA README has relative local links: {relative}"


def test_the_built_wheel_carries_the_bundled_golden_keys_and_docs(built_wheel: Path) -> None:
    sources = sorted(DATASET.glob("eval-*.json"))
    assert [p.name for p in sources] == [
        "eval-001_saucedemo_login_checkout.json",
        "eval-002_automationexercise_browse_cart.json",
        "eval-003_demoqa_forms.json",
        "eval-004_theinternet_alerts.json",
        "eval-005_lv_insurance_quote.json",
        "eval-006_ecommerce_mock.json",
        "eval-007_banking_mock.json",
        "eval-008_goto_navigation.json",
        "eval-010_ambiguous_mock.json",
    ]
    doc_sources = sorted(DOCS.glob("*.md"))
    assert len(doc_sources) == 4

    with zipfile.ZipFile(built_wheel) as archive:
        names = set(archive.namelist())
        for source in sources:
            member = f"scripts/eval/dataset/{source.name}"
            assert member in names, f"wheel is missing the bundled golden key {member}"
            shipped = archive.read(member)
            assert shipped.replace(b"\r\n", b"\n") == source.read_bytes().replace(b"\r\n", b"\n")
        for source in doc_sources:
            member = f"docs/rag_corpus/playwright/{source.name}"
            assert member in names, f"wheel is missing the bundled doc chunk {member}"
            shipped = archive.read(member)
            assert shipped.replace(b"\r\n", b"\n") == source.read_bytes().replace(b"\r\n", b"\n")

        # The other runtime data the loaders/assets read must stay in the wheel too.
        assert "src/rag_bundled.py" in names
        for path in sorted((ROOT / "src" / "data").rglob("*")):
            if path.is_file():
                name = path.relative_to(ROOT).as_posix()
                assert name in names, f"wheel is missing runtime data {name}"
        for path in sorted((ROOT / "src" / "ui" / "assets").rglob("*")):
            if path.is_file():
                name = path.relative_to(ROOT).as_posix()
                assert name in names, f"wheel is missing runtime data {name}"


def test_the_installed_wheel_loads_and_seeds_the_bundled_pack(built_wheel: Path, tmp_path: Path) -> None:
    """Run the installed wheel from a temp venv and a cwd outside the repo."""
    found = shutil.which("uv")
    if not found:
        pytest.skip("uv is not installed here, so the wheel cannot be installed")
    uv = str(found)

    venv = tmp_path / "venv"
    created = subprocess.run(
        [uv, "venv", "--python", sys.executable, str(venv)],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert created.returncode == 0, (created.stdout + created.stderr)[-1200:]
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    installed = subprocess.run(
        [uv, "pip", "install", "--python", str(python), "--no-deps", str(built_wheel)],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert installed.returncode == 0, (installed.stdout + installed.stderr)[-1200:]

    home = tmp_path / "home"
    local = tmp_path / "localappdata"
    appdata = tmp_path / "appdata"
    storage_root = tmp_path / "state"
    artefacts_root = tmp_path / "artefacts"
    workdir = tmp_path / "outside-repo"
    for folder in (home, local, appdata, storage_root, artefacts_root, workdir):
        folder.mkdir(parents=True, exist_ok=True)

    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("PYTHONPATH", "PYTHONHOME") and not key.startswith("TANCAT_") and not key.startswith("AITEST_")
    }
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "LOCALAPPDATA": str(local),
            "APPDATA": str(appdata),
            "TANCAT_STORAGE_ROOT": str(storage_root),
            "TANCAT_ARTEFACTS_ROOT": str(artefacts_root),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )

    script = r"""
import json
import os
import sys
from pathlib import Path

import src
from src import rag_bundled
from src.rag_bundled import (
    build_bundled_docs,
    build_bundled_patterns,
    bundled_dataset_dir,
    bundled_docs_dir,
    bundled_example_count,
    ensure_bundled_seeded,
)
from src.rag_store import golden_dedup_key

source = Path(rag_bundled.__file__).resolve()
assert source.is_relative_to(Path(sys.prefix).resolve()), source
assert "worktrees" not in str(source).lower(), source
assert Path(src.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())

assert bundled_example_count() == 99, bundled_example_count()
assert len(build_bundled_patterns()) == 114
chunks = build_bundled_docs()
assert len(chunks) == 35, len(chunks)
assert {c.source for c in chunks} == {
    "01-locators.md",
    "02-assertions.md",
    "03-actionability.md",
    "04-navigation.md",
}
assert bundled_dataset_dir().is_dir()
assert bundled_docs_dir().is_dir()
assert str(bundled_dataset_dir()).startswith(str(Path(sys.prefix).resolve()))


class MemoryStore:
    def __init__(self) -> None:
        self.is_empty = True
        self.counts: dict[str, int] = {}

    def counts_by_type(self) -> dict[str, int]:
        return dict(self.counts)

    def add_patterns(self, patterns: object) -> int:
        unique = len({golden_dedup_key(p) for p in patterns})
        self.counts["golden"] = unique
        self.is_empty = False
        return unique

    def add_docs(self, docs: object) -> tuple[int, int]:
        count = len(list(docs))
        self.counts["doc"] = count
        return count, 0


store = MemoryStore()
result = ensure_bundled_seeded(store=store)
assert result == {"status": "seeded", "golden": 99, "docs": 35, "version": 1}, result
marker = Path(os.environ["TANCAT_STORAGE_ROOT"]) / "evidence" / ".rag_bundled_seeded.json"
assert marker.is_file(), marker
assert json.loads(marker.read_text(encoding="utf-8"))["version"] == 1
assert ensure_bundled_seeded(store=store)["status"] == "skipped"
assert Path.home().resolve() == Path(os.environ["HOME"]).resolve()
print(
    json.dumps(
        {
            "example_count": 99,
            "patterns": 114,
            "docs": 35,
            "result": result,
            "marker": str(marker),
            "module": str(source),
        }
    )
)
"""
    ran = subprocess.run(
        [str(python), "-c", script],
        cwd=str(workdir),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert ran.returncode == 0, (ran.stdout + ran.stderr)[-2000:]
    payload = json.loads(ran.stdout.strip().splitlines()[-1])
    assert payload["example_count"] == 99
    assert payload["patterns"] == 114
    assert payload["docs"] == 35
    assert Path(payload["marker"]).resolve().is_relative_to(storage_root.resolve())
