"""t-2014: the xdist AppTest serialization lock must find helper-built AppTests.

d-0056 serializes every Streamlit AppTest protocol across workers. A file can
run an AppTest without spelling ``AppTest.from...`` itself, for example via
``tests.streamlit_app_test_helpers.build_sidebar_app``. The detector follows
local test imports so those files are locked too.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import tests.conftest as conftest

TESTS_DIR = Path(__file__).resolve().parent


def _item(path: Path) -> SimpleNamespace:
    return SimpleNamespace(path=path)


def test_the_detector_catches_the_helper_built_apptests_in_gateway_surfaces() -> None:
    """tests/test_gateway_surfaces.py uses build_sidebar_app, not AppTest.from_file."""
    source = TESTS_DIR / "test_gateway_surfaces.py"
    assert "AppTest.from" not in source.read_text(encoding="utf-8")
    assert conftest._is_apptest_file(_item(source))


def test_the_detector_catches_direct_apptests() -> None:
    for name in ("test_streamlit_layout.py", "test_startup_record.py", "test_t1970_jira_parity.py"):
        assert conftest._is_apptest_file(_item(TESTS_DIR / name)), name


def test_the_detector_leaves_ordinary_tests_unlocked() -> None:
    for name in ("test_tancat_name.py", "test_usage_meter.py", "test_installer_fingerprint.py"):
        assert not conftest._is_apptest_file(_item(TESTS_DIR / name)), name
