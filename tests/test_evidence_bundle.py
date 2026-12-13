"""A15 (t-1804): the evidence bundle has a non-interactive path.

The bundle could only be collected from the interactive menu, so a scripted or CI run
could not collect it at all. `python -m cli.evidence_cli bundle --package DIR` now
writes the same zip the menu writes - every file in the package's ``evidence/`` folder -
with no terminal, no prompt, one sentence on a real failure and exit 1, and it prints
where it wrote.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest


def _package(tmp_path: Path, *, files: int = 2) -> Path:
    """A generated test package with an evidence folder, as a finished run leaves it."""
    package = tmp_path / "pkg_alpha"
    evidence = package / "evidence"
    evidence.mkdir(parents=True)
    for index in range(files):
        (evidence / f"test_0{index + 1}.evidence.json").write_text(f'{{"step": {index}}}\n', encoding="utf-8")
        (evidence / f"shot_{index}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([index]))
    return package


def test_the_bundle_holds_every_evidence_file(tmp_path: Path) -> None:
    from src.evidence_bundle import create_evidence_bundle

    package = _package(tmp_path)

    path, files = create_evidence_bundle(package)

    assert path == package / "pkg_alpha_evidence.zip"
    assert files == 4
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
    assert names == {
        "evidence/test_01.evidence.json",
        "evidence/test_02.evidence.json",
        "evidence/shot_0.png",
        "evidence/shot_1.png",
    }, names


def test_an_output_path_is_honoured(tmp_path: Path) -> None:
    from src.evidence_bundle import create_evidence_bundle

    package = _package(tmp_path)
    target = tmp_path / "elsewhere" / "run.zip"

    path, _files = create_evidence_bundle(package, output=target)

    assert path == target and target.is_file()


def test_a_missing_package_says_so(tmp_path: Path) -> None:
    from src.evidence_bundle import EvidenceBundleError, create_evidence_bundle

    package = tmp_path / "missing"

    with pytest.raises(EvidenceBundleError) as excinfo:
        create_evidence_bundle(package)

    assert "does not exist" in str(excinfo.value)


def test_a_package_without_an_evidence_folder_says_so(tmp_path: Path) -> None:
    from src.evidence_bundle import EvidenceBundleError, create_evidence_bundle

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "test_x.py").write_text("def test_x(): pass\n", encoding="utf-8")

    with pytest.raises(EvidenceBundleError) as excinfo:
        create_evidence_bundle(package)

    assert "No evidence folder" in str(excinfo.value)
    assert not (package / "pkg_evidence.zip").exists()


def test_an_empty_evidence_folder_is_refused_not_zipped(tmp_path: Path) -> None:
    from src.evidence_bundle import EvidenceBundleError, create_evidence_bundle

    package = tmp_path / "pkg_empty"
    (package / "evidence").mkdir(parents=True)

    with pytest.raises(EvidenceBundleError) as excinfo:
        create_evidence_bundle(package)

    assert "empty" in str(excinfo.value)
    assert not (package / "pkg_empty_evidence.zip").exists()


# ---------------------------------------------------------------------------
# The command, as a script runs it (no terminal)
# ---------------------------------------------------------------------------


def test_the_cli_bundle_writes_the_files_a_bundle_has(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import cli.evidence_cli as cli

    package = _package(tmp_path)

    code = cli.main(["bundle", "--package", str(package)])

    out = capsys.readouterr()
    assert code == 0, out.err
    target = package / "pkg_alpha_evidence.zip"
    assert target.is_file()
    assert str(target) in out.out, "the command must say where it wrote"
    with zipfile.ZipFile(target) as archive:
        assert len(archive.namelist()) == 4


def test_the_cli_bundle_refuses_with_one_sentence_and_a_non_zero_exit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import cli.evidence_cli as cli

    package = tmp_path / "pkg_without_evidence"
    package.mkdir()

    code = cli.main(["bundle", "--package", str(package)])

    out = capsys.readouterr()
    assert code == 1
    assert out.err.startswith("ERROR: ")
    assert "No evidence folder" in out.err
    assert "Traceback" not in out.err
    assert not (package / "pkg_without_evidence.zip").exists()
