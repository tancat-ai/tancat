"""t-1942: the LV capture script follows the new walk (no deleted reveal call).

``scripts/eval/refresh_lv_capture.py`` still called
``JourneyScraper._reveal_hidden_sections`` twice after t-1929 removed that
method, so running the capture script failed with AttributeError. The walk now
records the page's true visibility - no section is forced visible - so the
script no longer reveals: it drives the quote flow and captures the page as
the walk sees it.

These tests load the script, check every scraper attribute it calls exists,
check nothing in first-party code still calls the removed method, and run the
capture against the local mock site on a free port into a temp file.
"""

from __future__ import annotations

import ast
import importlib.util
import socket
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "eval" / "refresh_lv_capture.py"
REMOVED = "_reveal_hidden_sections"


def _load_capture() -> Any:
    spec = importlib.util.spec_from_file_location("refresh_lv_capture_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_the_capture_script_loads_and_its_call_targets_exist() -> None:
    from scripts.mock_server import MockServer
    from src.journey_scraper import JourneyScraper
    from src.scraper import PageScraper

    module = _load_capture()
    assert callable(module.drive_quote_flow)
    assert callable(module.main)

    owners = {"JourneyScraper": JourneyScraper, "PageScraper": PageScraper, "MockServer": MockServer}
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    targets: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id in owners:
                targets.append((node.value.id, node.attr))
    assert targets, "no scraper call targets found in the capture script"
    for owner, attr in targets:
        assert hasattr(owners[owner], attr), f"{owner}.{attr} does not exist"
        assert attr != REMOVED, f"{owner}.{attr} was removed in t-1929"


def _attribute_calls(path: Path) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError, UnicodeDecodeError:
        return set()  # deliberate non-Python / broken fixtures
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            names.add(node.attr)
    return names


def test_no_first_party_code_calls_the_removed_reveal() -> None:
    from src.journey_scraper import JourneyScraper

    assert not hasattr(JourneyScraper, REMOVED)
    offenders: list[str] = []
    for folder in ("src", "scripts", "tests"):
        for path in (REPO_ROOT / folder).rglob("*.py"):
            if "__pycache__" in path.parts or "archive" in path.parts:
                continue
            if REMOVED in _attribute_calls(path):
                offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == []


def test_the_capture_runs_against_the_mock_and_records_true_visibility(tmp_path: Path, monkeypatch: Any) -> None:
    module = _load_capture()
    port = _free_port()
    monkeypatch.setattr(module, "URL", f"http://localhost:{port}/generated_tests/mock_insurance_site.html")
    out = tmp_path / "lv_capture.json"
    monkeypatch.setattr(module, "OUT", out)
    real_start = module.MockServer.start

    def start_on_free_port(*args: Any, **kwargs: Any) -> Any:
        kwargs["port"] = port
        return real_start(*args, **kwargs)

    monkeypatch.setattr(module.MockServer, "start", staticmethod(start_on_free_port))

    assert module.main() == 0
    assert out.exists()
    import json

    data = json.loads(out.read_text(encoding="utf-8"))
    elements = data["elements"]
    assert len(elements) > 100
    hidden = [e for e in elements if e.get("is_visible") is False]
    visible = [e for e in elements if e.get("is_visible") is True]
    # After the quote flow the last page is active: earlier .page sections are
    # recorded hidden (true visibility), never forced visible.
    assert hidden, "a non-active section must be recorded hidden"
    assert visible, "the active page controls must be recorded visible"
    ids = {e.get("id") for e in elements}
    for wanted in ("productCar", "paymentFull", "quoteRef", "excessInfo"):
        assert wanted in ids
