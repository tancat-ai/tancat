"""The wheel must carry the UI, its logo, and the two packaging commands.

This is a build test, not an install: it inspects the wheel hatchling produces.
The job report's install proof uses ``uv tool install`` from that wheel.
"""

from __future__ import annotations

import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _build_wheel(tmp_path: Path) -> Path:
    result = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-2000:]
    wheels = sorted(tmp_path.glob("*.whl"))
    assert len(wheels) == 1, wheels
    return wheels[0]


def test_the_wheel_contains_the_app_assets_and_commands(tmp_path: Path) -> None:
    wheel = _build_wheel(tmp_path)
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        assert "src/ui/streamlit_app.py" in names
        assert "src/ui/assets/logo.png" in names

        entry_points = next(name for name in names if name.endswith("entry_points.txt"))
        entry_text = archive.read(entry_points).decode("utf-8")
        assert "tancat = cli.main:main" in entry_text

        cli_source = archive.read("src/cli/main.py").decode("utf-8")
        assert 'add_parser("ui"' in cli_source
        assert "add_parser(" in cli_source and '"install-browser"' in cli_source


def test_the_root_shim_points_at_the_packaged_app() -> None:
    shim = (ROOT / "streamlit_app.py").read_text(encoding="utf-8")
    assert "from src.ui.streamlit_app import main" in shim
    assert "main()" in shim
