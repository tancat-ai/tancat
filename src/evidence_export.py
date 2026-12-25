"""Evidence export — CSV, NDJSON, and JUnit XML exporters.

All exporters consume the same filter parameters as
:class:`EvidenceIndex.search` so every format respects the same search
and facet constraints.  Designed to bridge the gap between the tool's
internal evidence format and external toolchains (Excel, Tableau, Splunk,
pandas, Jenkins, GitHub Actions, TestRail).

**One path (t-1488).** :func:`export_evidence` checks the Free-tier cap, builds the
bytes, writes a file or returns the text, and charges the meter only after a
successful write. No other public function here produces export bytes - the
per-format builders are private - so a caller cannot obtain an export without
the check.

Typical usage::

    from src.evidence_export import export_evidence
    from src.evidence_index import EvidenceIndex

    index = EvidenceIndex()
    csv_path = export_evidence(index, "csv", status="failed", output="evidence_failed.csv")
    browser_csv = export_evidence(index, "csv", status="failed")
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
import re
import socket
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from xml.etree.ElementTree import Element, SubElement, tostring

if TYPE_CHECKING:
    from src.evidence_index import EvidenceIndex

# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


def _in_package(result: object, package: str | None) -> bool:
    """True when *result* belongs to *package* (a directory name), else True.

    j-0286: the CLI menu writes these exports into a run's package, so it must
    not write every run's evidence into one file. The comparison is on the sidecar
    path's OWN package folder - the same rule for all three writers - and a
    result with no package recorded is kept, because dropping it silently would
    shrink an export for a reason the reader cannot see. The filter changes which
    rows are written, never what a row holds.
    """
    if not package:
        return True
    value = str(getattr(result, "sidecar_path", "") or "").replace(chr(92), "/").rstrip("/")
    return f"/{package}/" in f"/{value}/"


def _package_relative_sidecar_path(index: EvidenceIndex, sidecar_path: str) -> str:
    """Return a sidecar path relative to its package folder (POSIX separators).

    Evidence rows store absolute paths for lookup. An exported row instead names
    the path relative to the package it belongs to, so a CSV is portable across
    machines: ``evidence/test.evidence.json`` for a legacy package and
    ``../evidence/test.evidence.json`` for a run package (whose evidence folder
    sits beside ``package/``). A row with no package context falls back to the
    file name and never leaks an absolute path or drive letter.
    """
    abs_path = _sidecar_abs_path(index, sidecar_path)
    parent = abs_path.parent
    if parent.name == "evidence":
        run_dir = parent.parent
        if run_dir.parent.name == "runs" or (run_dir / "package").is_dir():
            package_root = run_dir / "package"
        else:
            package_root = run_dir
        try:
            rel = os.path.relpath(abs_path, package_root)
        except ValueError:
            rel = abs_path.name
        return rel.replace("\\", "/")
    return abs_path.name.replace("\\", "/")


def _csv_list_cell(values: object) -> str:
    """Join a step list for CSV with an unambiguous backslash-escaped form.

    ``|`` separates items, so a literal backslash, pipe, CR or LF in an item is
    escaped as ``\\``, ``\\|``, ``\\r`` or ``\\n``. Labels without those
    characters are unchanged, preserving the documented pipe-joined format while
    stopping a pipe or multi-line label from shifting or splitting cells.
    """
    if not values:
        return ""
    parts: list[str] = []
    for value in values if isinstance(values, (list, tuple)) else [values]:
        raw = "" if value is None else str(value)
        escaped = raw.replace("\\", "\\\\").replace("|", "\\|").replace("\r", "\\r").replace("\n", "\\n")
        parts.append(escaped)
    return "|".join(parts)


def _csv_text(
    index: EvidenceIndex,
    *,
    query: str = "",
    status: str | None = None,
    url_domain: str | None = None,
    condition_prefix: str | None = None,
    story_ref: str | None = None,
    step_type: str | None = None,
    test_package: str | None = None,
) -> str:
    """Export evidence metadata as a flat CSV table.

    One row per evidence sidecar.  Columns::

        test_name, condition_ref, story_ref, status, page_url,
        step_count, step_types, step_labels, duration_s,
        test_package, sidecar_path, reason, criterion, verdict,
        run_time, test_id, test_file

    ``sidecar_path`` is relative to the package folder (``evidence/...`` or
    ``../evidence/...``). ``step_types`` and ``step_labels`` are pipe-joined with
    backslash escaping for literal backslashes, pipes and newlines; other cells
    are RFC 4180 quoted by :mod:`csv` when they contain commas or newlines.

    Parameters
    ----------
    index:
        A populated :class:`EvidenceIndex`.
    query / status / url_domain / condition_prefix / story_ref / step_type:
        Same filter semantics as :meth:`EvidenceIndex.search`.
    output:
        If provided, write CSV to this path.  Otherwise return the CSV
        as a string.

    Returns
    -------
    str
        CSV content (or written-to path if *output* was provided).
    """
    results = index.search(
        query=query,
        status=status,
        url_domain=url_domain,
        condition_prefix=condition_prefix,
        story_ref=story_ref,
        step_type=step_type,
        limit=100_000,  # effectively unlimited for export
    )
    results = [r for r in results if _in_package(r, test_package)]

    buf = io.StringIO(newline="")
    buf.write("\ufeff")  # BOM for Excel UTF-8 detection

    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "test_name",
            "condition_ref",
            "story_ref",
            "status",
            "page_url",
            "step_count",
            "step_types",
            "step_labels",
            "duration_s",
            "test_package",
            "sidecar_path",
            "reason",
            "criterion",
            "verdict",
            "run_time",
            "test_id",
            "test_file",
        ]
    )

    file_cache: dict[str, tuple[str, str]] = {}
    for r in results:
        sidecar = _load_sidecar(index, r.sidecar_path)
        steps = sidecar.get("steps", []) if sidecar else []
        abs_path = _sidecar_abs_path(index, r.sidecar_path)
        _classname, test_file = _test_module_and_file(r, sidecar, abs_path, file_cache)
        writer.writerow(
            [
                r.test_name,
                r.condition_ref,
                r.story_ref,
                r.status,
                r.page_url,
                len(steps),
                _csv_list_cell([s.get("type", "") for s in steps]),
                _csv_list_cell([s.get("label", "") for s in steps]),
                sidecar.get("test", {}).get("duration_s", 0.0) if sidecar else 0.0,
                r.test_package,
                # Package-relative POSIX path: no drive letter, no machine home,
                # resolves from the package folder on any OS.
                _package_relative_sidecar_path(index, r.sidecar_path),
                _reason_for(sidecar, r.status),
                str((sidecar or {}).get("test", {}).get("criterion", "") or ""),
                _verdict_for(sidecar, r.status),
                _run_time_for(sidecar),
                str(r.test_name).split("[", 1)[0],
                test_file,
            ]
        )

    return buf.getvalue()


# ---------------------------------------------------------------------------
# NDJSON (newline-delimited JSON)
# ---------------------------------------------------------------------------


def _ndjson_text(
    index: EvidenceIndex,
    *,
    query: str = "",
    status: str | None = None,
    url_domain: str | None = None,
    condition_prefix: str | None = None,
    story_ref: str | None = None,
    step_type: str | None = None,
    test_package: str | None = None,
) -> str:
    """Export evidence as newline-delimited JSON (NDJSON / JSON Lines).

    One JSON object per line - the full sidecar data, plus the resolved test
    file in ``test[test_file]`` when it can be read from the package. Ready for
    ``jq``, ``pandas.read_json(lines=True)``, Splunk, or Elasticsearch.

    A sidecar that is missing or unreadable at export time is not silently
    dropped: its line is a documented placeholder object carrying
    ``evidence_missing: true``, the index's test facts, and an empty ``steps``
    list. That keeps the exported line count equal to the selected rows and
    makes the missing evidence visible to a reader.

    Parameters
    ----------
    index:
        A populated :class:`EvidenceIndex`.
    query / status / url_domain / condition_prefix / story_ref / step_type:
        Same filter semantics as :meth:`EvidenceIndex.search`.
    output:
        If provided, write NDJSON to this path.  Otherwise return the
        content as a string.

    Returns
    -------
    str
        NDJSON content (or written-to path if *output* was provided).
    """
    results = index.search(
        query=query,
        status=status,
        url_domain=url_domain,
        condition_prefix=condition_prefix,
        story_ref=story_ref,
        step_type=step_type,
        limit=100_000,
    )
    results = [r for r in results if _in_package(r, test_package)]

    lines: list[str] = []
    file_cache: dict[str, tuple[str, str]] = {}
    for r in results:
        sidecar = _load_sidecar(index, r.sidecar_path)
        abs_path = _sidecar_abs_path(index, r.sidecar_path)
        if sidecar is None:
            _classname, test_file = _test_module_and_file(r, None, abs_path, file_cache)
            placeholder_test: dict[str, Any] = {
                "name": r.test_name,
                "condition_ref": r.condition_ref,
                "story_ref": r.story_ref,
                "status": r.status,
                "duration_s": 0.0,
                "test_package": r.test_package,
                "sidecar_path": _package_relative_sidecar_path(index, r.sidecar_path),
            }
            if test_file:
                placeholder_test["test_file"] = test_file
            lines.append(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "evidence_missing": True,
                        "note": "Sidecar missing or unreadable at export time; fields come from the evidence index.",
                        "test": placeholder_test,
                        "steps": [],
                    },
                    ensure_ascii=False,
                )
            )
            continue
        from src.evidence_loader import effective_test_status

        test = sidecar.get("test", {}) if isinstance(sidecar.get("test"), dict) else {}
        honest = effective_test_status(test, sidecar.get("steps", []) if isinstance(sidecar.get("steps"), list) else [])
        test_update: dict[str, Any] = {}
        if honest != str(test.get("status") or ""):
            test_update["status"] = honest
        _classname, test_file = _test_module_and_file(r, sidecar, abs_path, file_cache)
        if test_file and not test.get("test_file"):
            test_update["test_file"] = test_file
        if test_update:
            sidecar = {**sidecar, "test": {**test, **test_update}}
        lines.append(json.dumps(sidecar, ensure_ascii=False))

    ndjson_text = "\n".join(lines)
    if lines:
        ndjson_text += "\n"

    return ndjson_text


# ---------------------------------------------------------------------------
# JUnit XML
# ---------------------------------------------------------------------------


def _junit_text(
    index: EvidenceIndex,
    *,
    query: str = "",
    status: str | None = None,
    url_domain: str | None = None,
    condition_prefix: str | None = None,
    story_ref: str | None = None,
    step_type: str | None = None,
    test_package: str | None = None,
    suite_name: str = "evidence_export",
    suite_timestamp: str | None = None,
    suite_hostname: str | None = None,
    include_attachments: bool = False,
) -> str:
    """Export evidence as a JUnit XML test report.

    One ``<testcase>`` per evidence sidecar. Failed and partial-pass sidecars get
    a ``<failure type="...">`` child; error sidecars get ``<error type="error">``;
    skipped sidecars get ``<skipped>``. The suite carries the required Windy
    Road/Ant attributes ``timestamp`` and ``hostname`` and the testcase carries a
    stable module-based ``classname`` and a ``file`` attribute where known.

    ``include_attachments`` adds ``system-out`` lines
    ``[[ATTACHMENT|relative/path]]`` for every recorded step screenshot. It must
    be switched on only by a caller that actually ships those evidence files
    beside the XML: a bare XML download with dangling paths would be a false
    promise to GitLab/Azure consumers.

    Parameters
    ----------
    index:
        A populated :class:`EvidenceIndex`.
    query / status / url_domain / condition_prefix / story_ref / step_type:
        Same filter semantics as :meth:`EvidenceIndex.search`.
    suite_name:
        Value for the ``<testsuite name="...">`` attribute.
    suite_timestamp / suite_hostname:
        Optional recorded/overridden suite metadata for reproducible exports.
    include_attachments:
        When true, emit ``system-out`` attachment markers for recorded screenshots.

    Returns
    -------
    str
        JUnit XML content.
    """
    results = index.search(
        query=query,
        status=status,
        url_domain=url_domain,
        condition_prefix=condition_prefix,
        story_ref=story_ref,
        step_type=step_type,
        limit=100_000,
    )
    results = [r for r in results if _in_package(r, test_package)]

    entries: list[tuple[Any, dict[str, Any] | None, Path]] = []
    for r in results:
        abs_path = _sidecar_abs_path(index, r.sidecar_path)
        sidecar = _load_sidecar(index, r.sidecar_path)
        entries.append((r, sidecar, abs_path))

    total = len(entries)
    # partial_pass is a test whose assertion was resolved by a fallback: it did
    # not verify its condition. Counting it as a pass would be a false green in
    # CI, so it is reported as a failure like any other non-verification.
    failures = sum(1 for r, _s, _p in entries if r.status in ("failed", "partial_pass"))
    errors = sum(1 for r, _s, _p in entries if r.status == "error")
    skipped = sum(1 for r, _s, _p in entries if r.status == "skipped")
    total_time = 0.0
    wall_time: float | None = None

    timestamp = _normalise_junit_timestamp(suite_timestamp) or _junit_suite_timestamp(entries)
    hostname = _xml_safe(suite_hostname).strip() if suite_hostname else _junit_hostname()
    if not hostname:
        hostname = "localhost"

    testsuites = Element("testsuites")
    suite = SubElement(
        testsuites,
        "testsuite",
        {
            "name": _xml_safe(suite_name),
            "tests": str(total),
            "failures": str(failures),
            "errors": str(errors),
            "skipped": str(skipped),
            "timestamp": _xml_safe(timestamp),
            "hostname": _xml_safe(hostname),
        },
    )

    file_cache: dict[str, tuple[str, str]] = {}
    for r, sidecar, abs_path in entries:
        test = sidecar.get("test", {}) if isinstance(sidecar, dict) else {}
        if not isinstance(test, dict):
            test = {}
        raw_duration = test.get("duration_s", 0.0) if sidecar else 0.0
        try:
            duration = float(raw_duration or 0.0)
        except TypeError, ValueError:
            duration = 0.0
        total_time += duration
        if wall_time is None and sidecar:
            raw_wall = sidecar.get("run_duration_s") or test.get("run_duration_s")
            if raw_wall:
                try:
                    wall_time = float(raw_wall)
                except TypeError, ValueError:
                    wall_time = None

        classname, test_file = _test_module_and_file(r, sidecar, abs_path, file_cache)
        testcase = SubElement(
            suite,
            "testcase",
            {
                "classname": _xml_safe(classname),
                "name": _xml_safe(f"{r.condition_ref}_{_slug(r.test_name)}"),
                "time": f"{duration:.3f}",
                "file": _xml_safe(test_file),
            },
        )

        properties: list[tuple[str, str]] = []
        condition_ref = str(r.condition_ref or test.get("condition_ref") or "").strip()
        story_ref = str(r.story_ref or test.get("story_ref") or "").strip()
        criterion = str(test.get("criterion") or "").strip()
        test_id = str(r.test_name or "").split("[", 1)[0].strip()
        for name, value in (
            ("condition_ref", condition_ref),
            ("story_ref", story_ref),
            ("criterion", criterion),
            ("test_id", test_id),
            ("test_file", test_file),
        ):
            if value:
                properties.append((name, _xml_safe(value)))
        if properties:
            props_elem = SubElement(testcase, "properties")
            for name, value in properties:
                SubElement(props_elem, "property", {"name": name, "value": value})

        reason = _reason_for(sidecar, r.status)
        if r.status == "error":
            error_elem = SubElement(
                testcase,
                "error",
                {
                    "type": "error",
                    "message": _xml_safe(reason) if reason else "Test error",
                },
            )
            if reason:
                error_elem.text = _xml_safe(reason)
        elif r.status in ("failed", "partial_pass"):
            failure_msg = reason
            if not failure_msg and r.status == "partial_pass":
                failure_msg = "Partial verification: the assertion was resolved by a fallback, not by its condition"
            failure_type = "partial_pass" if r.status == "partial_pass" else "failure"
            failure_elem = SubElement(
                testcase,
                "failure",
                {
                    "type": failure_type,
                    "message": _xml_safe(failure_msg) if failure_msg else "Test failed",
                },
            )
            if failure_msg:
                failure_elem.text = _xml_safe(failure_msg)
        elif r.status == "skipped":
            skipped_elem = SubElement(
                testcase,
                "skipped",
                {"message": _xml_safe(reason)} if reason else {},
            )
            if reason:
                skipped_elem.text = _xml_safe(reason)

        if include_attachments and sidecar:
            attachments: list[str] = []
            for step in sidecar.get("steps", []) or []:
                if not isinstance(step, dict):
                    continue
                shot = step.get("screenshot")
                if not shot:
                    continue
                marker_path = _xml_safe(str(shot).replace("\\", "/"))
                if marker_path and marker_path not in attachments:
                    attachments.append(marker_path)
            if attachments:
                system_out = SubElement(testcase, "system-out")
                system_out.text = "\n".join(f"[[ATTACHMENT|{path}]]" for path in attachments)

    suite.set("time", f"{(wall_time if wall_time is not None else total_time):.3f}")

    xml_text = '<?xml version="1.0" encoding="UTF-8"?>\n'
    xml_text += tostring(testsuites, encoding="unicode")

    return xml_text


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _xml_safe(value: object) -> str:
    """Return text containing only XML 1.0 legal characters.

    ElementTree escapes ``<``, ``&`` and quotes, but it does not reject or
    replace C0 control characters (for example ``0x0B`` from a captured browser
    error). Those characters make the file not well-formed XML, so GitLab,
    Azure and Jenkins reject the whole report. Keep tab/LF/CR and the legal
    XML 1.0 ranges; replace everything else with one space.
    """
    text = "" if value is None else str(value)
    out: list[str] = []
    for char in text:
        code = ord(char)
        if char in "\t\n\r" or 0x20 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD or 0x10000 <= code <= 0x10FFFF:
            out.append(char)
        else:
            out.append(" ")
    return "".join(out)


def _junit_now() -> str:
    """Wall time for a synthetic suite with no recorded sidecar/run timestamp."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")


def _junit_hostname() -> str:
    """Non-empty host name for JUnit's required ``hostname`` attribute."""
    try:
        value = socket.gethostname().strip()
    except OSError:
        value = ""
    return _xml_safe(value or "localhost")


def _normalise_junit_timestamp(value: object) -> str:
    """Return ``YYYY-MM-DDTHH:MM:SS`` for the strict JUnit Ant timestamp shape."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.strftime("%Y-%m-%dT%H:%M:%S")
    except ValueError:
        match = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})", raw)
        if match:
            return f"{match.group(1)}T{match.group(2)}"
        return ""


def _junit_suite_timestamp(entries: list[tuple[Any, dict[str, Any] | None, Path]]) -> str:
    """Choose a recorded timestamp when present, else current wall time.

    Sidecars written by a run carry started_at/finished_at; a recorded run's
    run.json carries the same. Reading those first makes fixture exports
    deterministic and reflects when the tests actually ran.
    """
    for _result, sidecar, abs_path in entries:
        if isinstance(sidecar, dict):
            raw_test = sidecar.get("test")
            test_block: dict[str, Any] = raw_test if isinstance(raw_test, dict) else {}
            for source in (sidecar, test_block):
                for key in ("finished_at", "started_at", "run_at", "timestamp"):
                    stamp = _normalise_junit_timestamp(source.get(key))
                    if stamp:
                        return stamp
        if abs_path.parent.name == "evidence":
            run_json = abs_path.parent.parent / "run.json"
            if run_json.is_file():
                try:
                    data = json.loads(run_json.read_text(encoding="utf-8"))
                except OSError, ValueError:
                    data = {}
                if isinstance(data, dict):
                    for key in ("finished_at", "started_at", "timestamp"):
                        stamp = _normalise_junit_timestamp(data.get(key))
                        if stamp:
                            return stamp
    return _normalise_junit_timestamp(_junit_now()) or "1970-01-01T00:00:00"


def _sidecar_abs_path(index: EvidenceIndex, sidecar_path: str) -> Path:
    """Resolve a result's sidecar path without raising for a vanished file."""
    try:
        return Path(index.get_test_package_path(sidecar_path))
    except Exception:
        return Path(str(sidecar_path))


def _test_module_and_file(
    result: object,
    sidecar: dict[str, Any] | None,
    abs_path: Path,
    cache: dict[str, tuple[str, str]] | None = None,
) -> tuple[str, str]:
    """Return ``(stable classname, test_file)`` for a sidecar's test module.

    The old JUnit writer used the package/run id as ``classname``, so every
    run looked like a new test class to Xray/Zephyr and the suite label moved
    with the run timestamp. Prefer the test file that defines the test
    function, then its stable module name (for example ``test_checkout``);
    keep the historical package-label fallback only when no test file exists
    (synthetic/legacy evidence directories).
    """
    test_name = ""
    for source in (
        sidecar.get("test") if isinstance(sidecar, dict) else None,
        getattr(result, "test_name", ""),
    ):
        if isinstance(source, dict):
            test_name = str(source.get("name") or "")
        elif source:
            test_name = str(source)
        if test_name:
            break
    base_name = test_name.split("[", 1)[0].strip()

    package_dir: Path | None = None
    if abs_path.parent.name == "evidence":
        run_package = abs_path.parent.parent / "package"
        if run_package.is_dir():
            package_dir = run_package
        elif abs_path.parent.parent.is_dir():
            package_dir = abs_path.parent.parent

    raw_sidecar_test = sidecar.get("test") if isinstance(sidecar, dict) else None
    sidecar_test: dict[str, Any] = raw_sidecar_test if isinstance(raw_sidecar_test, dict) else {}
    for key in ("test_file", "file_path", "file"):
        direct = str(sidecar_test.get(key) or "").strip()
        if direct:
            rel = direct.replace("\\", "/")
            module = rel[:-3].replace("/", ".") if rel.endswith(".py") else rel
            return module, rel

    if package_dir is not None:
        cache_key = str(package_dir.resolve())
        candidates: list[Path] = []
        manifest_path = package_dir / "package_manifest.json"
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except OSError, ValueError:
                manifest = {}
            for name in manifest.get("generated_test_files", []) if isinstance(manifest, dict) else []:
                path = package_dir / str(name)
                if path.is_file() and path not in candidates:
                    candidates.append(path)
        if not candidates:
            candidates = sorted(package_dir.glob("test_*.py"))
        chosen: Path | None = None
        for candidate in candidates:
            try:
                text = candidate.read_text(encoding="utf-8")
            except OSError:
                continue
            if base_name and re.search(rf"(?m)^\s*def\s+{re.escape(base_name)}\s*\(", text):
                chosen = candidate
                break
        if chosen is None and len(candidates) == 1:
            chosen = candidates[0]
        if chosen is not None:
            try:
                rel = chosen.resolve().relative_to(package_dir.resolve()).as_posix()
            except ValueError:
                rel = chosen.name
            module = rel[:-3].replace("/", ".") if rel.endswith(".py") else rel
            if cache is not None:
                cache[cache_key] = (module, rel)
            return module, rel
        if cache is not None and cache_key in cache:
            return cache[cache_key]

    if "runs" in abs_path.parts:
        stem = abs_path.name.replace(".evidence.json", "").split("[", 1)[0].strip()
        if stem:
            return _slug(stem) or "tancat", ""
    fallback = _slug(str(getattr(result, "test_package", "") or "tancat")) or "tancat"
    return fallback, ""


def _reason_for(sidecar: dict | None, status: str) -> str:
    """Why a test skipped or failed, from the sidecar's own fields."""
    if not sidecar:
        return ""
    test = sidecar.get("test", {}) or {}
    if status == "skipped":
        reason = str(test.get("skip_reason") or "").strip()
        if reason:
            return reason
        verdict = test.get("verdict") or {}
        if isinstance(verdict, dict) and verdict.get("reason"):
            return str(verdict["reason"])
        verification = test.get("verification") or {}
        if isinstance(verification, dict) and verification.get("reason"):
            return str(verification["reason"])
        return ""
    if status in ("failed", "error", "partial_pass"):
        error = _first_step_error(sidecar)
        if error:
            return error
        for step in sidecar.get("steps", []) or []:
            result = step.get("result") if isinstance(step, dict) else None
            if isinstance(result, dict) and result.get("failure_note"):
                return str(result["failure_note"])
        verdict = test.get("verdict") or {}
        if isinstance(verdict, dict) and verdict.get("reason"):
            return str(verdict["reason"])
    return ""


def _verdict_for(sidecar: dict | None, status: str) -> str:
    """The run-level verdict (not the generation-time verification strength)."""
    if not sidecar:
        return status
    test = sidecar.get("test", {}) or {}
    verdict = test.get("verdict")
    if status == "failed":
        # d-0304: a stale skipped verdict cannot hide a failed result.
        if not (isinstance(verdict, dict) and str(verdict.get("status") or "") in ("failed", "error")):
            return "failed - not verified"
    if isinstance(verdict, dict):
        label = str(verdict.get("label") or verdict.get("status") or "")
        if label:
            return label
    elif verdict:
        return str(verdict)
    verification = test.get("verification") or {}
    if status == "failed":
        return "failed - not verified"
    if status == "skipped":
        return "skipped"
    if isinstance(verification, dict) and verification.get("label"):
        return str(verification["label"])
    return str(status)


def _run_time_for(sidecar: dict | None) -> str:
    """The wall-clock time the run finished, from the sidecar."""
    if not sidecar:
        return ""
    for key in ("finished_at", "run_at", "timestamp", "started_at"):
        value = sidecar.get(key)
        if value:
            return str(value)
    return ""


#: The formats this module can produce, by the name the meter and the CLI use.
EXPORT_FORMATS: tuple[str, ...] = ("csv", "ndjson", "junit")


def export_evidence(
    index: EvidenceIndex,
    format_name: str,
    *,
    output: str | Path | None = None,
    charge_meter: bool = True,
    enforce_cap: bool = True,
    **filters: object,
) -> str:
    """**The one export path.** Every surface that exports evidence goes through here.

    Order, and it is deliberate (j-0311/t-1488, updated by t-2152):

    1. **check the cap** - the Free tier's monthly limit is asked first, so no caller
       can obtain export bytes without it;
    2. **build the bytes**;
    3. **write to a path, or return the text** for the browser - a file write uses a
       sibling temp file and an atomic replace, so a failed write leaves no partial
       file and no export charge;
    4. **charge the meter** - only after a successful write, unless the caller is the
       UI (see ``charge_meter``) or the tooling bypass below. The charge is keyed on
       destination + format + content, so repeating the same export to the same path
       counts once.

    ``charge_meter=False`` exists for one reason: Streamlit re-runs the whole script
    on every interaction, so the UI charges on the button's click instead - otherwise
    opening the page would count as an export. ``enforce_cap=False`` exists for one
    caller: ``scripts/parity_check.py``, our own CI tooling, which exports a
    throwaway index and must not be affected by a developer machine's export
    history. Both flags are named in ``tests/test_export_single_path.py`` so a new
    caller cannot quietly use them.

    Raises :class:`src.usage_meter.FreeTierLimitError` when the cap is spent.
    """
    if format_name not in EXPORT_FORMATS:
        raise ValueError(f"unknown export format {format_name!r}; expected one of {EXPORT_FORMATS}")
    if enforce_cap:
        _meter_check(format_name)

    builders = {"csv": _csv_text, "ndjson": _ndjson_text, "junit": _junit_text}
    text = builders[format_name](index, **filters)  # type: ignore[arg-type]

    if output is not None:
        target = Path(output)
        _write_text_atomic(target, text)
        if charge_meter:
            _meter_record(format_name, target, content_hash=_content_hash(text))
        return str(output)
    if charge_meter:
        _meter_record(format_name, "", content_hash=_content_hash(text))
    return text


def _write_text_atomic(path: Path, text: str) -> None:
    """Write *text* to *path* through a sibling temp file and an atomic replace.

    A failed write (missing parent, full disk, interrupted) leaves the destination
    untouched and removes the temp file, so there is no partial export to mistake
    for a complete one.
    """
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _content_hash(text: str) -> str:
    """Stable fingerprint of the export bytes for the meter's idempotency key."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load_sidecar(index: EvidenceIndex, sidecar_path: str) -> dict | None:
    """Load the full sidecar JSON from disk."""
    try:
        abs_path = index.get_test_package_path(sidecar_path)
        with open(abs_path, encoding="utf-8") as fh:
            return json.load(fh)  # type: ignore[no-any-return]
    except OSError, json.JSONDecodeError:
        return None


def _classname_from_url(url: str) -> str:
    """Derive a JUnit ``classname`` from a page URL.

    ``https://automationexercise.com/view_cart`` → ``automationexercise.view_cart``
    """
    if not url:
        return "unknown"
    try:
        from urllib.parse import urlparse

        parsed = urlparse(url if "://" in url else f"https://{url}")
        domain = parsed.netloc.replace("www.", "").split(".")[0]
        path = parsed.path.strip("/").replace("/", ".") or "root"
        # Strip common file extensions
        for ext in (".html", ".php", ".asp", ".aspx"):
            if path.endswith(ext):
                path = path[: -len(ext)]
        return f"{domain}.{path}"
    except Exception:
        return url.replace("://", "_").replace("/", ".")


def _slug(text: str) -> str:
    """Create a filename-safe, XML-attribute-safe slug."""
    return text.replace("[", "_").replace("]", "_").replace(" ", "_").replace("/", "_").replace("\\", "_").rstrip("_")


def _first_step_error(sidecar: dict | None) -> str:
    """Extract the first step error message from a sidecar."""
    if not sidecar:
        return ""
    for step in sidecar.get("steps", []):
        result = step.get("result", {})
        error = result.get("error")
        if error:
            return str(error)
        failure_note = result.get("failure_note")
        if failure_note:
            return str(failure_note)
    return ""


def _meter_check(format_name: str) -> None:
    """Refuse an export the deployment's tier does not allow (j-0311).

    The cap is enforced here, at the one place every evidence export passes, so the
    sentence on the pricing page and the behaviour agree. A metering fault never
    blocks an export; only a real tier refusal does.
    """
    try:
        from src.usage_meter import FreeTierLimitError, UsageMeter

        UsageMeter().assert_export_allowed(format_name)
    except FreeTierLimitError:
        raise
    except Exception:  # pragma: no cover - a broken meter must not break exports
        return


def _meter_record(format_name: str, output: str | Path, *, content_hash: str = "") -> None:
    """Best-effort record of one successful evidence export in the usage ledger.

    Phase 6e - metering must never break an export: any failure here is
    swallowed (a log line at most). The ledger lives inside the storage
    evidence dir; reads/writes are local, no network.
    """
    try:
        from src.usage_meter import UsageMeter

        UsageMeter().record_export(format_name, str(output), content_hash=content_hash)
    except Exception as exc:  # pragma: no cover - defensive
        logging.getLogger(__name__).warning("Usage meter could not record export: %s", exc)
