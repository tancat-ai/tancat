"""The evidence bundle: one zip of a package's evidence folder (A15, t-1804).

The pre-v1 checklist asks for a bundle a buyer can send on, and the only way to
make one was the interactive menu. A scripted or CI run could not collect it, so
"bundle the evidence" was a step a machine could not take.

This module is the one bundle path, shared by the menu and by
``python -m cli.evidence_cli bundle``:

* it zips **every file in ``<package>/evidence/``** - the sidecars, the
  screenshots and the evidence index - with paths relative to the package, so the
  zip opens to ``evidence/...`` and a reader can see what the run left behind;
* the bundle is deliberately raw evidence only: it has no manifest, file hashes,
  run/package id header, results database (unless a file already sits in the
  evidence folder), log or generated report. The archive names and file bytes are
  the record a reader can inspect;
* it never writes a partial zip: the archive is built under ``<name>.part`` and
  moved into place, so a failure leaves the old file (if any) untouched;
* a missing package, a missing evidence folder or an empty one raises
  :class:`EvidenceBundleError` with one sentence a person can act on - never a
  traceback, never an empty zip that looks like a successful bundle.

The older interactive path zipped an in-memory collection, which is empty in a
menu session that did not just capture screenshots; that is why the checklist row
saw no bundle. Both callers now use this file.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

__all__ = [
    "BUNDLE_SUFFIX",
    "EvidenceBundleError",
    "bundle_path_for",
    "create_evidence_bundle",
]

#: What a bundle is called when the caller does not name a path.
BUNDLE_SUFFIX = "_evidence.zip"


class EvidenceBundleError(ValueError):
    """The bundle could not be made, with one sentence saying which piece is missing."""


def bundle_path_for(package_dir: str | Path) -> Path:
    """Where a bundle for *package_dir* is written when no output is given."""
    package = Path(package_dir)
    return package / f"{package.name}{BUNDLE_SUFFIX}"


def create_evidence_bundle(
    package_dir: str | Path,
    output: str | Path | None = None,
) -> tuple[Path, int]:
    """Zip the package's evidence folder. Returns ``(path, files_written)``.

    Args:
        package_dir: The generated test package (the folder holding ``evidence/``).
        output: Where to write the zip. Defaults to ``<package>/<name>_evidence.zip``.

    Raises:
        EvidenceBundleError: the package or its evidence folder is missing, the
            folder is empty, or the zip cannot be written. The message is one
            sentence naming the thing that is wrong.
    """
    from src.paths import evidence_dir_for_package

    given = Path(package_dir)
    if given.is_file():
        # A test file belongs to its package folder.
        given = given.parent
    if not given.is_dir():
        raise EvidenceBundleError(f"The package folder {given} does not exist.")
    # Accept the package folder, the run folder (package/ + evidence/ beside
    # each other), or a test file inside the package.
    if given.name != "package" and (given / "package").is_dir() and (given / "evidence").is_dir():
        package = given / "package"
    else:
        package = given
    # The evidence folder for this package: sibling runs/<id>/evidence for a run
    # package, <package>/evidence for a legacy one (one resolver for both).
    evidence = evidence_dir_for_package(package)
    if not evidence.is_dir():
        raise EvidenceBundleError(
            f"No evidence folder for {package} - run the package's tests first, then bundle again."
        )

    target = Path(output) if output else bundle_path_for(package)
    files = sorted(path for path in evidence.rglob("*") if path.is_file() and path.resolve() != target.resolve())
    if not files:
        raise EvidenceBundleError(f"The evidence folder {evidence} is empty - there is nothing to bundle.")

    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    try:
        # Arcname always starts at evidence/, relative to the folder that holds
        # the evidence dir (package for legacy, run for the new layout).
        base = evidence.parent
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                archive.write(path, path.relative_to(base).as_posix())
        partial.replace(target)
    except OSError as exc:
        try:
            partial.unlink()
        except OSError:
            pass
        raise EvidenceBundleError(f"Could not write the bundle at {target}: {exc}") from exc
    return target, len(files)
