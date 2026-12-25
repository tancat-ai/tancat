"""Offline structural validator for the evidence JUnit XML export.

This is a test helper, not a live tracker client. It checks the contract the
evidence exporter promises for per-PR fixtures: well-formed XML, required suite
and testcase fields, suite counts matching the actual failure/error/skipped
children, stable class names (never a run id), timestamps, relative test files,
and traceability properties. A non-empty result lists every problem found.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime

REQUIRED_SUITE_ATTRS = ("name", "timestamp", "hostname", "tests", "failures", "errors", "time")
PROPERTY_NAMES = frozenset({"condition_ref", "story_ref", "criterion", "test_id", "test_file"})
_RUN_ID_RE = re.compile(r"^\d{8}-\d{6}-")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _positive_int(value: str | None) -> int | None:
    try:
        parsed = int(str(value))
    except TypeError, ValueError:
        return None
    return parsed if parsed >= 0 else None


def validate_evidence_junit(xml_text: str) -> list[str]:
    """Return the contract violations in *xml_text* (empty means valid)."""
    problems: list[str] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        return [f"not well-formed XML: {exc}"]
    if root.tag != "testsuites":
        return [f"root element is <{root.tag}>, expected <testsuites>"]

    suites = list(root)
    if not suites:
        return ["no <testsuite> element"]
    for suite in suites:
        if suite.tag != "testsuite":
            problems.append(f"unexpected direct child <{suite.tag}>")
            continue
        for attr in REQUIRED_SUITE_ATTRS:
            if not str(suite.get(attr) or "").strip():
                problems.append(f"testsuite missing required attribute {attr!r}")
        timestamp = str(suite.get("timestamp") or "")
        if timestamp:
            try:
                datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%S")
            except ValueError:
                problems.append(f"testsuite timestamp is not YYYY-MM-DDTHH:MM:SS: {timestamp!r}")
        counts: dict[str, int] = {}
        for attr in ("tests", "failures", "errors", "skipped"):
            raw = suite.get(attr)
            parsed = _positive_int(raw)
            if attr == "skipped" and raw is None:
                parsed = 0
            if parsed is None:
                problems.append(f"testsuite attribute {attr!r} is not a non-negative integer: {raw!r}")
            else:
                counts[attr] = parsed
        try:
            if float(str(suite.get("time") or "")) < 0:
                problems.append("testsuite time is negative")
        except ValueError:
            problems.append(f"testsuite time is not numeric: {suite.get('time')!r}")

        cases = suite.findall("testcase")
        failures = sum(1 for case in cases if case.find("failure") is not None)
        errors = sum(1 for case in cases if case.find("error") is not None)
        skipped = sum(1 for case in cases if case.find("skipped") is not None)
        if counts.get("tests") is not None and counts["tests"] != len(cases):
            problems.append(f"testsuite tests={counts['tests']} but {len(cases)} testcase child(ren)")
        for key, actual in (("failures", failures), ("errors", errors), ("skipped", skipped)):
            if counts.get(key) is not None and counts[key] != actual:
                problems.append(f"testsuite {key}={counts[key]} but {actual} {key} child(ren)")

        for index, case in enumerate(cases, 1):
            label = f"testcase #{index}"
            for attr in ("classname", "name", "time", "file"):
                if case.get(attr) is None:
                    problems.append(f"{label} missing attribute {attr!r}")
            classname = str(case.get("classname") or "").strip()
            if not classname:
                problems.append(f"{label} has empty classname")
            elif _RUN_ID_RE.match(classname):
                problems.append(f"{label} classname is a run id, not a stable module: {classname!r}")
            elif "/" in classname or "\\" in classname:
                problems.append(f"{label} classname is a path, not a module: {classname!r}")
            case_file = str(case.get("file") or "")
            if case_file and (case_file.startswith(("/", "\\")) or _DRIVE_RE.match(case_file) or "\\" in case_file):
                problems.append(f"{label} file is not a relative POSIX path: {case_file!r}")
            try:
                if float(str(case.get("time") or "")) < 0:
                    problems.append(f"{label} time is negative")
            except ValueError:
                problems.append(f"{label} time is not numeric: {case.get('time')!r}")

            terminals = [tag for tag in ("failure", "error", "skipped") if case.find(tag) is not None]
            if len(terminals) > 1:
                problems.append(f"{label} has multiple terminal children: {terminals}")
            for tag in terminals:
                elem = case.find(tag)
                assert elem is not None
                if tag in ("failure", "error") and not str(elem.get("type") or "").strip():
                    problems.append(f"{label} <{tag}> missing non-empty type")
                if not str(elem.get("message") or "").strip():
                    problems.append(f"{label} <{tag}> missing non-empty message")

            props = case.findall("properties/property")
            names: list[str] = []
            values: dict[str, str] = {}
            for prop in props:
                name = str(prop.get("name") or "")
                value = str(prop.get("value") or "")
                if not name:
                    problems.append(f"{label} property missing name")
                    continue
                if name not in PROPERTY_NAMES:
                    problems.append(f"{label} unknown property {name!r}")
                if not value:
                    problems.append(f"{label} property {name!r} has empty value")
                if name in names:
                    problems.append(f"{label} duplicate property {name!r}")
                names.append(name)
                values[name] = value
            if "test_id" not in values:
                problems.append(f"{label} missing required test_id property")
            condition_ref = values.get("condition_ref", "")
            if condition_ref and not str(case.get("name") or "").startswith(f"{condition_ref}_"):
                problems.append(f"{label} name does not start with condition_ref {condition_ref!r}")
    return problems
