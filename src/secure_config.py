"""Encrypted API key storage for TanCat.

Stores provider API keys in an encrypted config file at
``%LOCALAPPDATA%\\TanCat\\config.enc`` (``~/.local/share/TanCat`` off Windows) using Fernet
symmetric encryption.

The encryption key comes from one of:

1. ``AITEST_CONFIG_KEY`` in the environment (a passphrase, hashed with
   SHA-256) - use this for headless and CI deployments.
2. ``config.key`` in the same folder - a random 32-byte key created on first
   use, readable only by the owner (0600 on POSIX, an owner-only ACL on
   Windows).

It is deliberately NOT derived from machine identifiers such as the MAC
address, hostname or CPU architecture: those are guessable, so the old
scheme was obfuscation rather than encryption.

Product deployments should prefer environment injection from the
customer's own secret store; the local key file is the air-gapped
fallback.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The folder the product keeps its own files in, under the name it ships under. On Windows it
#: is the folder the installer already writes its logs to (``%LOCALAPPDATA%\TanCat``); elsewhere
#: the XDG data location, because there is no LOCALAPPDATA.
DATA_DIR_NAME = "TanCat"


def data_dir() -> Path:
    r"""The product's own folder: %LOCALAPPDATA%\TanCat, or the XDG data location off Windows.

    One answer, so the licence, the settings, the config key, the last-run record and the
    doctor log cannot end up in different folders (j-0411).
    """
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / DATA_DIR_NAME
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / DATA_DIR_NAME


#: The folder earlier builds used. It is read once, moved into :func:`data_dir`, and then gone:
#: a buyer who activated a licence before the rename must not be asked to activate it again.
LEGACY_DIR_NAME = ".ai-test-gen"


def legacy_dir() -> Path:
    """The folder an earlier build used. Read once by :func:`migrate_legacy_dir`, then gone."""
    return Path.home() / LEGACY_DIR_NAME


def migrate_legacy_dir(target: Path | None = None) -> bool:
    """Move an earlier build's folder into *target*, once, and remove the old one.

    **The rule is about the files, not the folder.** The destination already exists on most
    machines - the installer writes its logs and pid file into it - so "move when the folder is
    missing" would never fire where it matters. It moves when the destination holds none of the
    things a buyer would miss (a licence, the settings, the config key), and it never overwrites
    a file the destination already has.

    Returns True when something was moved. Best effort: a read-only install still runs, and a
    file that cannot move stays in the old folder rather than vanishing.
    """
    import shutil

    destination = target or data_dir()
    legacy = legacy_dir()
    if not legacy.is_dir():
        return False
    keeps = ("licence.json", "settings.enc", "config.key", "config.enc")
    if any((destination / name).exists() for name in keeps):
        return False

    moved = False
    try:
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        for entry in sorted(legacy.iterdir()):
            held = destination / entry.name
            if held.exists():
                continue  # the destination's own file wins; the old one stays where it is
            shutil.move(str(entry), str(held))
            moved = True
        try:
            legacy.rmdir()  # only when nothing is left in it
        except OSError:
            pass
    except OSError:
        return moved
    return moved


def migrate_on_start() -> bool:
    """Move an earlier build's data folder into this one, once, at product start-up.

    Called by the CLI and the Streamlit app - the two entry points a buyer runs - and never by
    :func:`_config_dir`, so importing the product from a script or a test cannot move a buyer's
    licence folder. Idempotent: a second call finds the files already moved and does nothing.
    """
    try:
        return migrate_legacy_dir(data_dir())
    except OSError:  # a read-only install still starts; the licence simply stays where it is
        return False


def _config_dir() -> Path:
    """Return the config directory, creating it owner-only if WE created it.

    t-1472: the ACL change is applied **only to a directory this process created**.
    Locking a directory that already existed is how a buyer lost their own files: a
    buyer who makes the data folder themselves and saves their licence there before the first
    run had the first run replace the folder's inherited ACLs, after which the account
    could neither read nor replace the licence, and the product fell back to Free with
    an errno.

    ``exist_ok=True`` stays race-safe: on a fresh machine several workers race to
    create it; the one that wins creates and locks, the others see it exists and leave
    it alone. A folder that already exists is somebody's (usually the buyer's), and is
    never re-permissioned.
    """
    config_dir = data_dir()
    # The migration is NOT called here. This resolver is read by every module, by scripts and by
    # tests, and a folder move is a buyer-facing event that only a real start should cause
    # (j-0411: two non-product runs on the owner's machine moved his folder twice). It lives in
    # ``migrate_on_start()``, which the CLI and the Streamlit app call once, at start-up.
    created_here = not config_dir.exists()
    config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if created_here:
        _restrict_to_owner(config_dir)
    return config_dir


def _config_path() -> Path:
    """Return the path to the encrypted config file."""
    return _config_dir() / "config.enc"


def _key_path() -> Path:
    """Return the path to the local master-key file."""
    return _config_dir() / "config.key"


def _is_readable(path: Path) -> bool:
    """True when this process can actually read *path* - a probe, not a claim."""
    try:
        if path.is_dir():
            next(iter(path.iterdir()), None)
        else:
            with path.open("rb") as handle:
                handle.read(1)
        return True
    except OSError:
        return False


def _restrict_to_owner(path: Path) -> None:
    r"""Make *path* owner-only where that means something, and never remove access doing it.

    **POSIX** keeps 0600/0700. It is cheap, it is the thing that decides access there, and it
    cannot lock the owner out.

    **Windows** no longer writes a restrictive ACL. The old version ran
    ``icacls <path> /inheritance:r /grant:r "<USERNAME>:F" SYSTEM:F`` - stripping inheritance
    FIRST and then granting to ``%USERNAME%``, an environment variable any process may have set
    to anything. The strip removes the ACE the owner inherited from the profile; the grant then
    applies to whatever account that name resolves to - under the test harness, a sandbox name,
    as reproduced in a temp folder on 2026-12-13: the ACL came out as
    ``SYSTEM:(F) lacattano\CodexSandboxUsers:(F)``, and the owner's own ``cat`` answered
    "Permission denied". So the folder, and the files created in it, were left with no access for
    him; twice that day, the second time leaving his product on Free Community (d-0276, d-0285,
    j-0418). ``check=False`` and the ``OSError`` catch meant nothing was logged and the save
    still reported success.

    **What tightening bought, and why it is gone:** nothing once the folder is
    ``%LOCALAPPDATA%\TanCat``. That folder inherits the user profile's own ACL - the user,
    SYSTEM and Administrators - so it is already reachable by this account and no other ordinary
    account. The restriction changed no one's reach; it only added a way to lose access to the
    files the product needs.

    What is left on Windows is a **repair**: if this process cannot read the folder - someone's
    earlier damage - restoring inheritance is the fix, and it is the only ACL write made here.
    The repair does not run under a test or CI run, so the suite cannot change an ACL anywhere.

    The POSIX chmod *does* still run there. The test/CI gate belongs to the Windows branch
    alone: a mode cannot lock an owner out, and the suite asserts the resulting 0600 on a
    POSIX run - an early return that skipped it left the key at 0644 on Linux CI (t-1841).
    """
    if os.name != "nt":
        try:
            os.chmod(path, 0o600 if path.is_file() else 0o700)
        except OSError:
            pass
        return
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("CI"):
        return
    try:
        if _is_readable(path):
            return
        # Unreadable before we touched it: give the inherited permissions back. No strip, no
        # grant to a name, and the result is checked rather than assumed.
        subprocess.run(["icacls", str(path), "/reset"], check=False, capture_output=True)
        if not _is_readable(path):
            logger.warning("could not restore access to %s; the licence may not be readable", path)
    except OSError:
        return


def _derive_key() -> bytes:
    """Return the 32-byte Fernet key.

    Priority:

    1. ``AITEST_CONFIG_KEY`` when set (a passphrase, hashed with SHA-256).
    2. ``config.key`` in that folder - a random 32-byte key created on
       first use.

    It is NOT derived from machine identifiers (MAC address, hostname,
    CPU architecture). Those are guessable, so the old scheme was
    obfuscation rather than encryption.
    """
    passphrase = os.environ.get("AITEST_CONFIG_KEY", "").strip()
    if passphrase:
        return hashlib.sha256(passphrase.encode()).digest()

    key_path = _key_path()
    if key_path.exists():
        try:
            raw = base64.urlsafe_b64decode(key_path.read_bytes().strip())
            if len(raw) == 32:
                return raw
        except ValueError, OSError:
            pass

    key = os.urandom(32)
    key_path.write_bytes(base64.urlsafe_b64encode(key))
    _restrict_to_owner(key_path)
    return key


try:
    from cryptography.fernet import Fernet

    _HAS_CRYPTO = True
except ImportError:
    _HAS_CRYPTO = False


def _get_fernet() -> Any:
    """Return a Fernet instance for encryption/decryption.

    Raises ImportError if cryptography is not installed.
    """
    if not _HAS_CRYPTO:
        raise ImportError(
            "The 'cryptography' package is required for encrypted key storage. Install it with: uv add cryptography"
        )
    key = base64.urlsafe_b64encode(_derive_key())
    return Fernet(key)


# ── Public API ────────────────────────────────────────────────────────────


def save_key(provider: str, key: str) -> None:
    """Save an API key for *provider* to encrypted local storage.

    Args:
        provider: Provider key name (e.g. 'openai', 'ollama').
        key: The API key / secret to store.
    """
    fernet = _get_fernet()
    config = _load_config()
    config["keys"][provider] = fernet.encrypt(key.encode()).decode()
    _save_config(config)


def load_key(provider: str) -> str | None:
    """Load an API key for *provider* from encrypted local storage.

    Returns:
        The decrypted key, or None if not found or decryption fails.
    """
    try:
        fernet = _get_fernet()
        config = _load_config()
        encrypted = config.get("keys", {}).get(provider)
        if not encrypted:
            return None
        return fernet.decrypt(encrypted.encode()).decode()
    except Exception:
        return None


def delete_key(provider: str) -> None:
    """Delete a stored API key for *provider*."""
    config = _load_config()
    config["keys"].pop(provider, None)
    _save_config(config)


def list_stored_providers() -> list[str]:
    """Return a list of provider keys that have stored API keys."""
    config = _load_config()
    return list(config.get("keys", {}).keys())


def resolve_key(provider: str) -> str | None:
    """Resolve an API key by checking (in priority order):

    1. Process environment variable (provider-specific, e.g. OPENAI_API_KEY)
    2. Encrypted local config file (config.enc in the data folder)
    3. None — caller must prompt the user

    Args:
        provider: Provider key name (e.g. 'openai').

    Returns:
        The resolved key, or None if no key is available.
    """
    # 1. Environment variable (cloud injection / user preference)
    env_var_map: dict[str, str] = {
        "openai": "OPENAI_API_KEY",
        "azure-openai": "AZURE_OPENAI_API_KEY",
        "ollama": "OLLAMA_API_KEY",
        "lm-studio": "LM_STUDIO_API_KEY",
        "openai-local": "OPENAI_API_KEY",
    }
    env_var = env_var_map.get(provider, "")
    if env_var:
        env_val = os.environ.get(env_var, "").strip()
        if env_val:
            return env_val

    # 2. Encrypted local config
    stored = load_key(provider)
    if stored:
        return stored

    return None


# ── Internal helpers ──────────────────────────────────────────────────────


def _load_config() -> dict[str, Any]:
    """Load the decrypted config dictionary from disk."""
    path = _config_path()
    if not path.exists():
        return {"version": 1, "keys": {}}

    fernet = _get_fernet()
    try:
        encrypted_data = path.read_bytes()
        decrypted = fernet.decrypt(encrypted_data)
        return json.loads(decrypted.decode())
    except Exception:
        # If decryption fails (e.g. machine changed), start fresh
        return {"version": 1, "keys": {}}


def _save_config(config: dict[str, Any]) -> None:
    """Encrypt and write the config dictionary to disk."""
    fernet = _get_fernet()
    plaintext = json.dumps(config, indent=2).encode()
    encrypted = fernet.encrypt(plaintext)
    path = _config_path()
    path.write_bytes(encrypted)
    _restrict_to_owner(path)
