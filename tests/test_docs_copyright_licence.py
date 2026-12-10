"""d-0169: the docs footer's licence name is derived, never typed.

The published footer kept naming the previous licence after the product changed,
because ``mkdocs.yml`` held a typed string. These tests pin the derivation:
the name comes from the repository's own licence file, at build time, and a
``copyright:`` line cannot be typed into ``mkdocs.yml`` to go stale again.

The command a reader can run to see the corrected text:

    uv run --no-sync mkdocs build --strict && grep -o "Business Source License 1.1" site/index.html
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import mkdocs_licence_copyright as hook

REPO_ROOT = Path(__file__).resolve().parent.parent
LICENCE = REPO_ROOT / "LICENSE"
MKDOCS = REPO_ROOT / "mkdocs.yml"


def test_the_repository_licence_names_itself() -> None:
    name = hook.licence_name(LICENCE.read_text(encoding="utf-8"))

    assert name == "Business Source License 1.1"


def test_an_explicit_short_name_wins_when_the_file_carries_one() -> None:
    """An SPDX line is the licence file's own short-name field."""
    text = "Some short notice.\nSPDX-License-Identifier: BUSL-1.1\n\nBusiness Source License 1.1\n"

    assert hook.licence_name(text) == "BUSL-1.1"


def test_a_versioned_title_is_read_from_the_text() -> None:
    """Both forms a licence file uses: one line, or a title with its version below."""
    assert hook.licence_name("Business Source License 1.1\n\nbody\n") == "Business Source License 1.1"
    assert hook.licence_name("Example Public License\nVersion 2.0, January 2004\n\nbody\n") == (
        "Example Public License 2.0"
    )


def test_a_title_with_no_version_is_read_near_the_top() -> None:
    assert hook.licence_name("MIT License\n\nPermission is hereby granted...\n") == "MIT License"


def test_a_body_sentence_is_not_mistaken_for_the_title() -> None:
    body = "\n" * 60 + "You may use this License for any purpose.\n"

    assert hook.licence_name(body, spdx_fallback="BUSL-1.1") == "BUSL-1.1"


def test_the_spdx_id_in_pyproject_is_the_last_resort() -> None:
    assert hook.licence_name("nothing that names itself\n", spdx_fallback="BUSL-1.1") == "BUSL-1.1"
    assert hook.licence_name("nothing that names itself\n") == "See LICENSE"


def test_the_footer_line_names_the_author_and_the_licence() -> None:
    assert (
        hook.copyright_line("Cat Tan Operations Ltd", "Business Source License 1.1")
        == "Cat Tan Operations Ltd - Business Source License 1.1"
    )
    assert hook.copyright_line("", "MIT License") == "MIT License"


def test_the_holder_and_company_number_are_read_from_the_licence_parameters() -> None:
    """The footer names the company and its number, taken from the file (d-0169)."""
    holder = hook.licensor(LICENCE.read_text(encoding="utf-8"))

    assert holder == "Cat Tan Operations Ltd, company number 17576111"


def test_a_licence_with_no_licensor_parameter_yields_no_holder() -> None:
    assert hook.licensor("MIT License\n\nPermission is hereby granted...\n") == ""


def test_the_hook_sets_the_footer_from_the_real_licence_file() -> None:
    config = {"site_author": "Some Other Co", "copyright": "TanCat - Some Old Licence 1.0"}

    updated = hook.on_config(config)

    # The holder comes from LICENSE's Licensor parameter, not from site_author.
    assert updated["copyright"] == "Cat Tan Operations Ltd, company number 17576111 - Business Source License 1.1"
    assert "Some Old Licence" not in updated["copyright"]


def test_a_missing_licence_file_still_sets_a_footer_naming_the_author(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fallback the docstring promises, made real (review of PR 256).

    The hook used to return the config untouched here, and mkdocs.yml no longer types
    a copyright - so the footer rendered nothing at all. It now names the author and
    points at the licence.
    """
    monkeypatch.setattr(hook, "LICENCE_FILE", tmp_path / "missing-LICENSE")

    updated = hook.on_config({"site_author": "Cat Tan Operations Ltd"})

    assert updated["copyright"] == "Cat Tan Operations Ltd - BUSL-1.1"


def test_a_missing_licence_file_and_no_pyproject_still_says_see_licence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook, "LICENCE_FILE", tmp_path / "missing-LICENSE")
    monkeypatch.setattr(hook, "PYPROJECT_FILE", tmp_path / "missing-pyproject.toml")

    updated = hook.on_config({"site_author": "Cat Tan Operations Ltd"})

    assert updated["copyright"] == "Cat Tan Operations Ltd - See LICENSE"


def test_a_missing_licence_file_with_no_site_author_is_still_not_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook, "LICENCE_FILE", tmp_path / "missing-LICENSE")
    monkeypatch.setattr(hook, "PYPROJECT_FILE", tmp_path / "missing-pyproject.toml")

    updated = hook.on_config({"site_author": ""})

    assert updated["copyright"] == "See LICENSE"


def test_mkdocs_yml_types_no_licence_name_and_loads_the_hook() -> None:
    """The guard: a typed name cannot come back, because the key is not there."""
    config = yaml.safe_load(MKDOCS.read_text(encoding="utf-8"))

    assert "copyright" not in config, "the footer's copyright is derived, not typed (d-0169)"
    assert "mkdocs_licence_copyright.py" in (config.get("hooks") or [])
