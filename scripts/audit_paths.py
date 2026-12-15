#!/usr/bin/env python3
"""Path audit - no writer builds its own output path, and nothing roots a path in the cwd.

j-0430, audit t-1886. Before this gate every writer picked its own default (a checkout's
``generated_tests``, a workspace's ``evidence``, ``%TEMP%``), so one run could scatter its package,
evidence, log and results across four trees. Now :func:`src.paths.run_paths` decides every output
path, and this script fails the build when a module starts deciding one itself again.

What it flags (AST, not regex - a string in a comment is not a call site):

- **hardcoded-output-dir**: a path built from the string literal ``"generated_tests"`` or
  ``"evidence"`` outside ``src/paths.py`` (the resolver) and its allowlist. One place knows the
  layout; everyone else takes a ``RunPaths``.
- **cwd-rooted**: ``Path.cwd()`` / ``os.getcwd()`` used to build a path. An installed copy must
  not write wherever it was launched from.
- **writer-owned-temp**: ``tempfile.mkdtemp`` / ``TemporaryDirectory`` outside a short allowlist
  (OCR page scratch, locator codegen scratch, the eval runner's per-test work dir).

Usage::

    python scripts/audit_paths.py [--json] [--scope src scripts]

Exit codes: 0 = clean; 1 = at least one violation (or a scan error).

Every allowlist entry carries its reason; a new one is a decision, not a default.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_SCOPE = ("src", "scripts")

#: (path or path prefix, rule) -> why this site is allowed to build its own path.
#: A file entry matches that file; an entry ending in "/" matches everything under it.
ALLOWLIST: dict[tuple[str, str], str] = {
    ("src/paths.py", "hardcoded-output-dir"): "the one resolver - defines the layout",
    ("src/storage.py", "hardcoded-output-dir"): "the storage backend the resolver's workspace sits on",
    ("src/paths.py", "cwd-rooted"): "the resolver never uses cwd; kept for its own guard test",
    ("src/ocr_backends.py", "writer-owned-temp"): "RapidOCR page scratch, deleted straight after decode",
    ("src/locator_repair.py", "writer-owned-temp"): "isolated codegen scratch, deleted with the temp dir",
    ("scripts/eval/eval_runner.py", "writer-owned-temp"): "per-test pytest work dir, temporary by design",
    ("scripts/eval/eval_harness.py", "cwd-rooted"): "argparse --help/error text only, not a path root",
    ("scripts/debug.py", "cwd-rooted"): "debug CLI prints the current dir for the operator",
    # Phase 1 (j-0430) moved the product's writers onto src/paths.py. These modules still READ or
    # list evidence sidecars by folder name; they are not output writers and move in Phase 2.
    (
        "src/package_report.py",
        "hardcoded-output-dir",
    ): "falls back to <package>/evidence for a package outside a run folder",
    ("src/evidence_bundle.py", "hardcoded-output-dir"): "reads an evidence bundle",
    ("src/evidence_loader.py", "hardcoded-output-dir"): "reads evidence sidecars",
    ("src/evidence_report.py", "hardcoded-output-dir"): "reads evidence sidecars",
    ("src/evidence_tracker.py", "hardcoded-output-dir"): "evidence sidecar fallback for a non-run package",
    ("src/export_service.py", "hardcoded-output-dir"): "reads evidence for export",
    ("src/report_formatters.py", "hardcoded-output-dir"): "reads evidence for a report",
    ("src/locator_repair.py", "hardcoded-output-dir"): "reads evidence for repair",
    ("src/pipeline_artifact_manager.py", "hardcoded-output-dir"): "reads the package's evidence list",
    ("src/pipeline_run_service.py", "hardcoded-output-dir"): "locates evidence for a save",
    ("src/self_healing.py", "hardcoded-output-dir"): "reads evidence for repair",
    ("src/ui/streamlit_app.py", "hardcoded-output-dir"): "lists evidence for the UI",
    ("src/ui/ui_evidence.py", "hardcoded-output-dir"): "lists evidence for the UI",
    ("src/ui_pipeline.py", "hardcoded-output-dir"): "lists evidence sidecars for the UI",
    ("src/cli/pipeline_runner.py", "hardcoded-output-dir"): "lists evidence for the menu",
    # Phase 2 (a later job) moves these scripts onto run_paths(); they are not product writers.
    ("scripts/", "hardcoded-output-dir"): "legacy script - Phase 2 moves it to run_paths()",
    ("scripts/", "writer-owned-temp"): "legacy script temp dir - Phase 2",
    ("scripts/", "cwd-rooted"): "legacy script cwd - Phase 2",
}

#: Fixture snapshots of generated test code - not modules (they are deliberately fragments).
SKIP_PREFIXES = ("scripts/eval/captures",)

_HARDCODED = {"generated_tests", "evidence"}
_TEMP_FUNCS = {"mkdtemp", "TemporaryDirectory"}


@dataclass
class Violation:
    file: str
    line: int
    rule: str
    detail: str


@dataclass
class AuditResult:
    scanned_files: int = 0
    errors: list[str] = field(default_factory=list)
    violations: list[Violation] = field(default_factory=list)


def _is_cwd_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr in {"cwd", "getcwd"}:
        return True
    return False


def _is_path_call(node: ast.AST) -> bool:
    """Path(...), Path(...) / "x", os.path.join(...), <expr> / "x"."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return True
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id in {"Path", "PurePath", "PureWindowsPath", "PurePosixPath"}:
            return True
        if isinstance(func, ast.Attribute) and func.attr == "join":
            return True
    return False


def _string_constants(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _temp_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr in _TEMP_FUNCS:
        return True
    return isinstance(func, ast.Name) and func.id in _TEMP_FUNCS


def audit_file(path: Path, display: str) -> list[Violation]:
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:  # a tree that does not parse is an error, not a pass
        return [Violation(display, exc.lineno or 0, "parse-error", str(exc))]

    found: list[Violation] = []
    seen: set[tuple[int, str]] = set()

    def add(node: ast.AST, rule: str, detail: str) -> None:
        site = (getattr(node, "lineno", 0), rule)
        if site in seen:
            return
        seen.add(site)
        found.append(Violation(display, site[0], rule, detail))

    for node in ast.walk(tree):
        if _is_path_call(node):
            try:
                names = _string_constants(node)
            except RecursionError:  # pragma: no cover - absurdly deep tree
                names = []
            hit = [name for name in names if name in _HARDCODED or name.endswith(("/generated_tests", "/evidence"))]
            if hit:
                add(node, "hardcoded-output-dir", f"path built from {sorted(set(hit))}")
            if any(_is_cwd_call(child) for child in ast.walk(node)):
                add(node, "cwd-rooted", "path built from Path.cwd()/os.getcwd()")
        if _temp_call(node):
            add(node, "writer-owned-temp", "tempfile call outside the allowlist")
    return found


def _allowed(display: str, rule: str) -> bool:
    if (display, rule) in ALLOWLIST:
        return True
    return any(key.endswith("/") and key_rule == rule and display.startswith(key) for (key, key_rule) in ALLOWLIST)


def run_audit(scope: tuple[str, ...] | list[str] = DEFAULT_SCOPE) -> AuditResult:
    result = AuditResult()
    for entry in scope:
        root = Path(entry)
        if not root.is_absolute():
            root = _REPO_ROOT / root
        if not root.exists():
            result.errors.append(f"scope path does not exist: {entry}")
            continue
        for path in sorted(root.rglob("*.py")):
            if "__pycache__" in path.parts or "node_modules" in path.parts:
                continue
            try:
                display = path.resolve().relative_to(_REPO_ROOT.resolve()).as_posix()
            except ValueError:
                display = path.as_posix()
            if any(display.startswith(prefix) for prefix in SKIP_PREFIXES):
                continue
            result.scanned_files += 1
            for violation in audit_file(path, display):
                if violation.rule == "parse-error":
                    result.errors.append(f"{display}:{violation.line}: {violation.detail}")
                    continue
                if _allowed(display, violation.rule):
                    continue
                result.violations.append(violation)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail when a writer builds its own output path.")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--scope", nargs="*", default=list(DEFAULT_SCOPE))
    args = parser.parse_args(argv)

    result = run_audit(args.scope)
    if args.as_json:
        print(
            json.dumps(
                {
                    "scanned_files": result.scanned_files,
                    "violations": [v.__dict__ for v in result.violations],
                    "errors": result.errors,
                },
                indent=2,
            )
        )
    else:
        for violation in result.violations:
            print(f"VIOLATION {violation.file}:{violation.line} [{violation.rule}] {violation.detail}")
        for error in result.errors:
            print(f"ERROR {error}")
        print(f"Scanned {result.scanned_files} file(s); {len(result.violations)} path violation(s).")
    return 0 if not result.violations and not result.errors else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
