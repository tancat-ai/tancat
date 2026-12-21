"""Workspace-isolated storage abstraction.

Centralises all path construction so no module in the project constructs
``Path("generated_tests")`` or ``Path("evidence")`` directly.  The default
workspace (``"default"``) mirrors the current repo-root layout for
backwards compatibility; named workspaces isolate data under a subdirectory.

Usage::

    from src.storage import get_storage, init_storage

    # At app startup (Streamlit / CLI):
    init_storage(workspace="my-project")

    # Anywhere that needs a path:
    storage = get_storage()
    tests_dir = storage.generated_tests_dir()
    db_path = storage.db_path()
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol

# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


class StorageBackend(Protocol):
    """Interface for storage backends.

    ``LocalStorageBackend`` is the only implementation shipped today.
    S3 / GCS / Azure Blob backends can be added later without changing
    consumer code - they just need to satisfy this protocol.
    """

    @property
    def workspace(self) -> str: ...

    @property
    def root(self) -> Path: ...

    @property
    def state_root(self) -> Path: ...

    @property
    def artefacts_root(self) -> Path: ...

    def workspace_dir(self) -> Path: ...
    def state_workspace_dir(self) -> Path: ...
    def generated_tests_dir(self) -> Path: ...
    def runs_dir(self) -> Path: ...
    def evidence_dir(self) -> Path: ...
    def db_path(self) -> Path: ...
    def rag_path(self) -> Path: ...
    def ensure_dirs(self) -> None: ...


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def dev_repo_root() -> Path:
    """The checkout that holds this module - the DEV/TEST storage root only (j-0430).

    Used when ``TANCAT_DEV_STORAGE=1`` (never by the product) so the repository's own tests and
    scripts can keep a checkout-local folder. It never falls back to ``Path.cwd()``: an installed
    copy must not write wherever it was launched from.
    """
    current = Path(__file__).resolve().parent
    for candidate in [current, *current.parents]:
        if (candidate / "pyproject.toml").exists():
            return candidate
    return current.parent


#: Older name kept for imports that still read it (tests, scripts). Same function.
_find_repo_root = dev_repo_root


def _default_root() -> Path:
    """The storage root when the caller names none: the user data folder (j-0430).

    Resolution order lives in :func:`src.paths.storage_root` - explicit, then
    ``TANCAT_STORAGE_ROOT`` / ``AITEST_STORAGE_ROOT``, then the user data folder. Never cwd.
    """
    from src.paths import storage_root

    return storage_root()


# ---------------------------------------------------------------------------
# Local filesystem backend
# ---------------------------------------------------------------------------


#: The folder in this checkout that is published as the website. A workspace inside it would put
#: generated tests and evidence beside the pages - and the deploy used to copy the folder whole, so
#: such a run published them (q-0434, q-0438, t-1821). The workspace is refused there now, so
#: nothing is written into the published folder in the first place.
PUBLISHED_DIR_NAME = "landing"


def published_dir(root: Path | None = None) -> Path | None:
    """The checkout's published folder, when this really is a checkout with a site in it."""
    candidate = (root or _find_repo_root()) / PUBLISHED_DIR_NAME
    if (candidate / "index.html").is_file():
        return candidate.resolve()
    return None


class LocalStorageBackend:
    """Local filesystem storage with workspace isolation.

    State and user-made artefacts have separate roots by default::

        <state_root>/<workspace>/evidence/       # results DB, RAG store
        <artefacts_root>/<workspace>/runs/       # run folders (src/paths.py)
        <artefacts_root>/<workspace>/generated_tests/

    With the default workspace there is no workspace subdirectory. A single
    explicit root (``LocalStorageBackend(root=tmp)``, or any one-root env in
    src.paths) makes both roots the same, preserving the isolated test/dev
    behaviour.
    """

    def __init__(
        self,
        root: Path | None = None,
        workspace: str = "default",
        *,
        state_root: Path | None = None,
        artefacts_root: Path | None = None,
    ) -> None:
        if root is not None:
            single = Path(root)
            self._state_root = Path(state_root) if state_root is not None else single
            self._artefacts_root = Path(artefacts_root) if artefacts_root is not None else single
            self._explicit_roots = True
        else:
            from src.paths import artefacts_root as resolve_artefacts_root
            from src.paths import state_root as resolve_state_root

            self._state_root = Path(state_root) if state_root is not None else resolve_state_root()
            self._artefacts_root = Path(artefacts_root) if artefacts_root is not None else resolve_artefacts_root()
            self._explicit_roots = state_root is not None or artefacts_root is not None
        self._workspace = workspace
        self._refuse_published_workspace()
        self.ensure_dirs()

    def _refuse_published_workspace(self) -> None:
        """Refuse a workspace inside the published folder (t-1821, q-0434, q-0438).

        The cause of the leak, not its symptom: a run aimed at ``landing/`` used to write
        ``evidence/`` and ``generated_tests/`` beside the pages, and a folder-copy deploy published
        them. Nothing can be written there now, so there is nothing to exclude afterwards. The
        manifest in part 1 remains a second, independent boundary.
        """
        for root in {self._state_root, self._artefacts_root}:
            published = published_dir(root)
            if published is None:
                continue
            target = self.workspace_dir().resolve()
            try:
                target.relative_to(published)
            except ValueError:
                continue
            raise ValueError(
                f"The workspace cannot live inside {PUBLISHED_DIR_NAME}/ - that folder is published as "
                "the website, so a run there would put its evidence and generated tests on the public "
                f"site. Choose another workspace name (TANCAT_WORKSPACE), another artefacts root "
                f"(TANCAT_ARTEFACTS_ROOT) or another storage root (AITEST_STORAGE_ROOT); {target} is "
                f"inside {published}."
            )

    # -- properties ----------------------------------------------------------

    @property
    def workspace(self) -> str:
        return self._workspace

    @property
    def root(self) -> Path:
        """The state root (legacy name; kept for callers that used the one root)."""
        return self._state_root

    @property
    def state_root(self) -> Path:
        return self._state_root

    @property
    def artefacts_root(self) -> Path:
        return self._artefacts_root

    @property
    def explicit_roots(self) -> bool:
        """True when a root was passed explicitly (or through a single-root env)."""
        return self._explicit_roots

    # -- path builders -------------------------------------------------------

    def workspace_dir(self) -> Path:
        """Artefacts workspace directory: ``<artefacts_root>/<workspace>/`` or the root for default."""
        if self._workspace == "default":
            return self._artefacts_root
        return self._artefacts_root / self._workspace

    def state_workspace_dir(self) -> Path:
        """State workspace directory: ``<state_root>/<workspace>/`` or the root for default."""
        if self._workspace == "default":
            return self._state_root
        return self._state_root / self._workspace

    def generated_tests_dir(self) -> Path:
        """``<artefacts_root>/<workspace>/generated_tests/``."""
        return self.workspace_dir() / "generated_tests"

    def runs_dir(self) -> Path:
        """``<artefacts_root>/<workspace>/runs/`` - the parent of every run folder (src/paths.py)."""
        return self.workspace_dir() / "runs"

    def evidence_dir(self) -> Path:
        """State workspace evidence dir: ``<state_root>/<workspace>/evidence/``."""
        return self.state_workspace_dir() / "evidence"

    def db_path(self) -> Path:
        """``<state_root>/<workspace>/evidence/run_results.sqlite``."""
        return self.evidence_dir() / "run_results.sqlite"

    def rag_path(self) -> Path:
        """``<state_root>/<workspace>/evidence/rag_store.db``."""
        return self.evidence_dir() / "rag_store.db"

    # -- lifecycle -----------------------------------------------------------

    def ensure_dirs(self) -> None:
        """Create the artefacts generated-tests folder and the state evidence folder."""
        self.generated_tests_dir().mkdir(parents=True, exist_ok=True)
        self.evidence_dir().mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

_storage: StorageBackend | None = None


#: Environment overrides for the lazy default (CI/action use). The UI/CLI
#: call :func:`init_storage` explicitly and are unaffected; a bare pytest
#: subprocess (the generated-package conftest) resolves through here, so the
#: action points the lazy singleton at the runner-mount workspace with
#: ``AITEST_STORAGE_ROOT`` + ``TANCAT_WORKSPACE`` and the conftest's
#: ``FlowMemoryStore()`` writes the learned store exactly where the caller's
#: cache step persists it (spec §3 goal 13, ``learn: true``).
_AITEST_ROOT_ENV = "AITEST_STORAGE_ROOT"
_TANCAT_WORKSPACE_ENV = "TANCAT_WORKSPACE"


def get_storage() -> StorageBackend:
    """Return the global storage singleton.

    If not yet initialised this lazily creates a ``LocalStorageBackend``
    with ``workspace="default"`` so that every module can safely call
    ``get_storage()`` without worrying about startup ordering. The lazy
    default resolves through ``src.paths``: ``TANCAT_STORAGE_ROOT`` /
    ``AITEST_STORAGE_ROOT`` / ``TANCAT_DEV_STORAGE`` keep one isolated root,
    ``TANCAT_ARTEFACTS_ROOT`` overrides the visible artefacts root, and with
    no env the state stays in the data folder while artefacts default to the
    visible Documents/TanCat folder. ``TANCAT_WORKSPACE`` selects the workspace.
    """
    global _storage
    if _storage is None:
        env_workspace = os.environ.get(_TANCAT_WORKSPACE_ENV, "").strip()
        _storage = LocalStorageBackend(workspace=env_workspace or "default")
    return _storage


def init_storage(
    root: Path | None = None,
    workspace: str = "default",
) -> StorageBackend:
    """Initialise (or re-initialise) the storage singleton.

    Call once at application startup::

        # Streamlit
        init_storage(workspace=os.environ.get("WORKSPACE", "default"))

        # CLI
        init_storage(workspace=args.workspace)
    """
    global _storage
    _storage = LocalStorageBackend(root=root, workspace=workspace)
    return _storage


def reset_storage() -> None:
    """Reset the storage singleton (for test isolation)."""
    global _storage
    _storage = None
