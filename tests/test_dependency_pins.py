"""t-1651: the dependency pins that a fresh install depends on.

A clean machine has no uv cache, so every dependency must arrive as a wheel. The one
that did not was faiss-cpu (RAG's vector index, via milvus-lite): the t-1648 installer
proof watched uv build 1.12.0 from source, which needs swig and MSVC, and fail. The
first faiss-cpu release with cp314 wheels is 1.13.1, so this repository now declares a
floor and these tests hold it.

They also protect the two pins that are deliberate and easy to "tidy": pymilvus 3.0.0
(the gRPC keepalive regression, measured in three-site UAT) and milvus-lite (RAG is a
product feature; it is not optional). No network, no install: these read the manifests.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = REPO_ROOT / "pyproject.toml"
LOCK = REPO_ROOT / "uv.lock"

#: The first faiss-cpu release with cp314 wheels. Below this a fresh install builds faiss
#: from source (verified on PyPI, 2026-12-09).
FAISS_WHEEL_FLOOR = (1, 13, 1)


def _pyproject() -> dict:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))


def _lock() -> dict:
    return tomllib.loads(LOCK.read_text(encoding="utf-8"))


def _requirement(name: str) -> str:
    for requirement in _pyproject()["project"]["dependencies"]:
        if requirement.split(">")[0].split("=")[0].split("[")[0].strip() == name:
            return requirement
    raise AssertionError(f"{name} is not a declared dependency")


def _locked_version(name: str) -> str:
    for package in _lock()["package"]:
        if package.get("name") == name:
            return str(package.get("version", ""))
    raise AssertionError(f"{name} is not in uv.lock")


def _version_tuple(text: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in text.split("."):
        digits = "".join(c for c in chunk if c.isdigit())
        if digits == "":
            break
        parts.append(int(digits))
    return tuple(parts)


def test_faiss_cpu_has_a_floor_that_ships_cp314_wheels() -> None:
    """The blocker of t-1648: below 1.13.1 a fresh install tries to compile faiss."""
    requirement = _requirement("faiss-cpu")
    assert ">=" in requirement, f"faiss-cpu has no lower bound: {requirement!r}"

    floor = requirement.split(">=", 1)[1].split(",")[0].strip()
    assert _version_tuple(floor) >= FAISS_WHEEL_FLOOR, (
        f"faiss-cpu floor {floor} is below {'.'.join(map(str, FAISS_WHEEL_FLOOR))}, where the "
        "cp314 wheels start: a machine with no uv cache would build it from source"
    )


def test_the_lock_resolves_faiss_cpu_to_a_wheel_version() -> None:
    """The clone path (`uv sync`) must not build faiss either."""
    locked = _version_tuple(_locked_version("faiss-cpu"))
    assert locked >= FAISS_WHEEL_FLOOR, f"uv.lock pins faiss-cpu {'.'.join(map(str, locked))}, which has no cp314 wheel"


def test_rag_stays_a_product_dependency() -> None:
    """RAG is a feature, not an option: milvus-lite and pymilvus are project deps."""
    dependencies = " ".join(_pyproject()["project"]["dependencies"])
    assert "milvus-lite" in dependencies, "milvus-lite left the project dependencies"
    assert "pymilvus" in dependencies, "pymilvus left the project dependencies"

    optional = _pyproject()["project"].get("optional-dependencies", {})
    for extra, requirements in optional.items():
        joined = " ".join(requirements)
        assert "milvus-lite" not in joined and "pymilvus" not in joined, (
            f"RAG moved into the optional extra {extra!r}; it is used in several places and must "
            "stay installed by default"
        )


def test_the_pymilvus_pin_says_it_is_known_good_not_current() -> None:
    """A bump must meet the note, not delete it.

    3.0.3 and 3.0.4 exist. Nobody has run them. The pin means "the last version we know
    works", and a future reader must not mistake it for "the best version" - so the note
    beside it has to keep naming the untested releases and the shape that would settle it.
    """
    text = PYPROJECT.read_text(encoding="utf-8")
    assert "KNOWN GOOD, not current" in text, "the pin no longer says what it means"
    for untested in ("3.0.3", "3.0.4"):
        assert untested in text, f"the note no longer names {untested} as untested"
    assert "scripts/uat.py --all-sites" in text, (
        "the note no longer says which run would settle a bump; the ten-minute probe is not it"
    )


def test_milvus_lite_stays_at_the_tested_version() -> None:
    """The store half of the keepalive fix; the bisect moved milvus-lite once, and this is
    the version the three-site UAT ran on."""
    requirement = _requirement("milvus-lite")
    assert "==3.2.2" in requirement, f"milvus-lite moved off the tested version: {requirement!r}"


def test_pymilvus_stays_at_the_keepalive_version() -> None:
    """3.0.2 stopped the client recovering from the gRPC ping throttle."""
    requirement = _requirement("pymilvus")
    assert "==3.0.0" in requirement, f"pymilvus is no longer pinned to 3.0.0: {requirement!r}"

    text = PYPROJECT.read_text(encoding="utf-8")
    assert "keepalive" in text.lower(), "the keepalive note that explains the pin has gone"
    assert "Too many pings" in text, "the note no longer names the symptom the pin fixes"


def test_grpcio_is_not_constrained_again() -> None:
    """The bisect cleared grpcio; the fix is pymilvus 3.0.0, and that pin is what stays.

    History, because this rule has now been inverted once. `grpcio==1.83.0` was pinned as
    belt and braces after the RAG keepalive bisect (t-0685) - a pin its own note admitted
    the bisect had cleared. t-1657 read the record back: the bisect blamed pymilvus
    3.0.2's channel/reconnect lifecycle (3.0.2 = 2 failed operations, 3.0.0 = 0; the
    three-site UAT: 6 failed vs 0), and grpcio was never the cause. t-1654's probe showed
    nothing on either version because it tested the wrong suspect.

    So a constraint on grpcio is a regression: it makes developers resolve a version buyers
    never run, and it buys nothing. The pymilvus pin below is the actual fix and must stay.
    """
    constraints = _pyproject()["tool"]["uv"].get("constraint-dependencies", [])
    assert not any(c.startswith("grpcio") for c in constraints), (
        f"grpcio is constrained again ({constraints}); the keepalive fix is pymilvus==3.0.0, "
        "and the bisect cleared grpcio (t-1657, t-1658)"
    )

    text = PYPROJECT.read_text(encoding="utf-8")
    assert "bisect" in text.lower(), "the note that records the bisect has gone"
    assert "CLEARED" in text or "cleared" in text, "the note no longer says grpcio was cleared"


def test_the_pins_this_job_did_not_change_are_still_declared() -> None:
    """Spot check: the audit covered these, and none of them silently disappeared."""
    for name in ("streamlit", "plotly", "pandas", "sentence-transformers", "milvus-lite"):
        requirement = _requirement(name)
        assert "==" in requirement, f"{name} lost its exact pin during the audit: {requirement!r}"


def test_torch_is_held_below_2_16_for_rapidocr() -> None:
    """torch 2.16 refuses rapidocr 3.10.1's legacy checkpoint (owner 2026-12-24).

    The pin, the lock, the Dependabot ignore and the dependency holds table in
    CONTRIBUTING.md are one decision: keep CPU OCR working on torch 2.15 until
    rapidocr supports 2.16 or the post-launch OCR review revisits it.
    """
    requirement = _requirement("torch")
    assert ">=2.0" in requirement and "<2.16" in requirement, f"torch lost its <2.16 range: {requirement!r}"

    locked = [str(p.get("version", "")) for p in _lock()["package"] if p.get("name") == "torch"]
    assert locked, "uv.lock has no torch entry"
    for version in locked:
        parsed = _version_tuple(version)
        assert (2, 15) <= parsed < (2, 16), f"uv.lock torch is {version}; it must resolve on 2.15.x, below 2.16"

    pyproject_text = PYPROJECT.read_text(encoding="utf-8")
    assert "torch 2.16 refuses rapidocr 3.10.1" in pyproject_text
    assert "post-launch OCR review" in pyproject_text
    assert 'torch = { index = "pytorch-cpu" }' in pyproject_text

    dependabot = (REPO_ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    assert 'dependency-name: "torch"' in dependabot
    assert "post-launch OCR review" in dependabot

    contributing = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "rapidocr 3.10.1's legacy PyTorch checkpoint" in contributing
    assert "OCR review q-0576" in contributing
    assert "2027-03-31" in contributing


def test_python_is_capped_below_315_until_the_wheel_stack_supports_it() -> None:
    """j-0571: cap below 3.15 so uv does not pick 3.15 for a fresh install.

    faiss-cpu (via milvus-lite) ships cp314 wheels only; on Python 3.15 a
    fresh `uv tool install tancat` cannot resolve it. The cap makes uv select
    the latest 3.14 release on a clean machine.
    """
    pyproject = _pyproject()
    spec = pyproject["project"]["requires-python"]
    assert spec == ">=3.14,<3.15", f"requires-python is {spec!r}; Python 3.15 has no faiss-cpu wheel yet"
    lock = _lock()
    assert lock["requires-python"] == spec, "uv.lock requires-python disagrees with pyproject.toml"
