"""d-0385: the built wheel ships the Streamlit config beside the app it styles.

The repository keeps the config at ``.streamlit/config.toml``, which Streamlit
reads from the launch cwd. An installed ``tancat ui`` runs the app from
site-packages, not the repository, so the file has to travel inside the wheel at
``src/ui/.streamlit/config.toml`` - the script-level location Streamlit 1.69
also reads (after cwd and home). These tests build the wheel, inspect the
artefact, and resolve the stacked config for the app path the launcher hands to
Streamlit; the negative control is an app with no sibling .streamlit folder
(the old b6146f0a wheel), which must fall back to the Streamlit defaults.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CONFIG_SOURCE = ROOT / ".streamlit" / "config.toml"
CONFIG_MEMBER = "src/ui/.streamlit/config.toml"
APP_MEMBER = "src/ui/streamlit_app.py"


@pytest.fixture(scope="module")
def built_wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the wheel once for the packaging assertions in this module."""
    found = shutil.which("uv")
    if not found:
        pytest.skip("uv is not installed here, so no wheel can be built")
    out = tmp_path_factory.mktemp("wheel")
    result = subprocess.run(
        [str(found), "build", "--wheel", "--out-dir", str(out)],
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


def test_the_built_wheel_carries_the_streamlit_config_beside_the_app(built_wheel: Path) -> None:
    """Fails on the old b6146f0a wheel, which had no .streamlit entry at all."""
    with zipfile.ZipFile(built_wheel) as archive:
        names = set(archive.namelist())
        assert APP_MEMBER in names
        assert CONFIG_MEMBER in names, (
            "the wheel has no src/ui/.streamlit/config.toml, so an installed tancat ui "
            "cannot read the minimal toolbar or the TanCat theme"
        )
        shipped = archive.read(CONFIG_MEMBER)

    source = CONFIG_SOURCE.read_bytes()
    assert shipped.replace(b"\r\n", b"\n") == source.replace(b"\r\n", b"\n")

    config = tomllib.loads(shipped.decode("utf-8"))
    assert config["client"]["toolbarMode"] == "minimal"
    assert config["theme"]["base"] == "dark"
    assert config["theme"]["primaryColor"] == "#15803d"


def test_sdist_include_keeps_the_config_for_a_wheel_built_from_sdist() -> None:
    """A wheel built from the sdist must still find the force-include source."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    sdist = config["tool"]["hatch"]["build"]["targets"]["sdist"]
    assert "/.streamlit/config.toml" in sdist["include"]


def test_the_installed_launcher_resolves_the_shipped_config(built_wheel: Path, tmp_path: Path) -> None:
    """The app path ``tancat ui`` starts resolves the config from the installed wheel.

    Extracts the wheel as site-packages, runs the wheel's own ``_ui_command``
    with subprocess.call stubbed to capture its command, then asks Streamlit's
    config loader for the options with that same app as the main script - the
    lookup ``streamlit run`` performs. The plain copy of the app with no
    .streamlit folder is the old-wheel control.
    """
    installed = tmp_path / "installed"
    with zipfile.ZipFile(built_wheel) as archive:
        archive.extractall(installed)

    app = installed / APP_MEMBER
    assert app.is_file()
    assert (installed / CONFIG_MEMBER).is_file()

    plain_app = tmp_path / "old" / "src" / "ui" / "streamlit_app.py"
    plain_app.parent.mkdir(parents=True)
    shutil.copy2(app, plain_app)
    assert not (plain_app.parent / ".streamlit").exists()

    home = tmp_path / "home"
    local = tmp_path / "localappdata"
    appdata = tmp_path / "appdata"
    workdir = tmp_path / "outside-repo"
    for folder in (home, local, appdata, workdir):
        folder.mkdir(parents=True, exist_ok=True)

    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("PYTHONPATH", "PYTHONHOME") and not key.startswith(("TANCAT_", "AITEST_", "STREAMLIT_"))
    }
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "LOCALAPPDATA": str(local),
            "APPDATA": str(appdata),
            "PYTHONPATH": str(installed),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )

    script = r"""
import argparse
import json
import sys
from pathlib import Path

import src.cli.main as cli

captured = []


def fake_call(command, *args, **kwargs):
    captured.append(list(command))
    return 0


cli.subprocess.call = fake_call
rc = cli._ui_command(argparse.Namespace(port=8599))
command = captured[0]
launcher_app = Path(command[command.index("run") + 1]).resolve()

import streamlit.config as streamlit_config
from streamlit.config import get_config_options


def resolved(target):
    streamlit_config._main_script_path = str(target)
    options = get_config_options(force_reparse=True)
    return {
        "toolbarMode": options["client.toolbarMode"].value,
        "theme_base": options["theme.base"].value,
        "primaryColor": options["theme.primaryColor"].value,
    }


print(
    "RESULT:"
    + json.dumps(
        {
            "rc": rc,
            "launcher_app": str(launcher_app),
            "installed": resolved(launcher_app),
            "old_wheel_control": resolved(Path(sys.argv[1])),
        }
    )
)
"""

    result = subprocess.run(
        [sys.executable, "-c", script, str(plain_app)],
        cwd=str(workdir),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-2000:]
    payload = next(
        json.loads(line.removeprefix("RESULT:")) for line in result.stdout.splitlines() if line.startswith("RESULT:")
    )

    assert payload["rc"] == 0
    assert Path(payload["launcher_app"]) == app.resolve()
    assert payload["installed"] == {
        "toolbarMode": "minimal",
        "theme_base": "dark",
        "primaryColor": "#15803d",
    }
    assert payload["old_wheel_control"] == {
        "toolbarMode": "auto",
        "theme_base": None,
        "primaryColor": None,
    }
