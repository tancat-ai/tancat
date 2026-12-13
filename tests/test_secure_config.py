"""Tests for src/secure_config.py — encrypted API key storage."""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from typing import Any

import pytest

import src.secure_config as secure_config
from src.secure_config import (
    _config_dir,
    _config_path,
    _derive_key,
    _get_fernet,
    _load_config,
    _save_config,
    delete_key,
    list_stored_providers,
    load_key,
    resolve_key,
    save_key,
)


@pytest.fixture(autouse=True)
def _isolate_master_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test gets its own key file and no passphrase in the environment."""
    monkeypatch.setattr("src.secure_config._key_path", lambda: tmp_path / "config.key")
    monkeypatch.delenv("AITEST_CONFIG_KEY", raising=False)


class TestKeyDerivation:
    """Tests for the encryption key derivation."""

    def test_derive_key_returns_32_bytes(self) -> None:
        key = _derive_key()
        assert len(key) == 32
        assert isinstance(key, bytes)

    def test_derive_key_is_stable(self) -> None:
        """Key should be deterministic for the same machine."""
        key1 = _derive_key()
        key2 = _derive_key()
        assert key1 == key2

    def test_derive_key_is_not_empty(self) -> None:
        key = _derive_key()
        assert key != b"\x00" * 32

    def test_key_file_is_created_owner_only(self) -> None:
        _derive_key()
        key_file = secure_config._key_path()
        assert key_file.exists()
        if os.name != "nt":
            assert (key_file.stat().st_mode & 0o777) == 0o600

    def test_a_new_key_file_gives_a_new_key(self) -> None:
        first = _derive_key()
        secure_config._key_path().unlink()
        second = _derive_key()
        assert first != second

    def test_passphrase_env_overrides_key_file(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AITEST_CONFIG_KEY", "correct horse battery staple")
        assert _derive_key() == hashlib.sha256(b"correct horse battery staple").digest()
        assert not secure_config._key_path().exists()


class TestConfigPaths:
    """Tests for config file paths."""

    def test_config_dir_is_the_app_folder(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """j-0411: the product's own folder is %LOCALAPPDATA%\\TanCat on Windows."""
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setattr(secure_config, "migrate_legacy_dir", lambda *_a, **_k: False)
        d = _config_dir()
        assert d == tmp_path / "TanCat"

    def test_off_windows_it_is_the_xdg_data_location(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
        assert secure_config.data_dir() == tmp_path / "share" / "TanCat"

    def test_with_neither_it_is_under_the_home_folder(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        assert secure_config.data_dir() == tmp_path / ".local" / "share" / "TanCat"

    def test_config_path_ends_with_config_enc(self) -> None:
        p = _config_path()
        assert p.name == "config.enc"
        assert p.parent.name == "TanCat"

    def test_key_path_ends_with_config_key(self) -> None:
        assert secure_config._key_path().name == "config.key"


class TestConfigDirCreation:
    """_config_dir must be safe when several workers create it at once.

    With parallel CI (pytest-xdist) every worker reaches this on a fresh
    machine; the old check-then-create code raised FileExistsError for all
    but the first. The local run never hit it because the directory already
    existed on this machine.
    """

    def test_creates_a_fresh_config_dir(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setattr(secure_config, "migrate_legacy_dir", lambda *_a, **_k: False)
        monkeypatch.setattr(secure_config, "_restrict_to_owner", lambda _path: None)

        created = secure_config._config_dir()

        assert created == tmp_path / "TanCat"
        assert created.is_dir()

    def test_two_concurrent_creators_do_not_raise(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        target = tmp_path / "TanCat"
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setattr(secure_config, "migrate_legacy_dir", lambda *_a, **_k: False)
        monkeypatch.setattr(secure_config, "_restrict_to_owner", lambda _path: None)

        original_exists = Path.exists
        barrier = threading.Barrier(2, timeout=5)

        def exists_with_a_pause(self: Path) -> bool:
            result = original_exists(self)
            if self == target and not result:
                # Hold both threads at the old check until each has seen
                # "missing", so the mkdir race is deterministic.
                barrier.wait()
            return result

        monkeypatch.setattr(Path, "exists", exists_with_a_pause)
        errors: list[Exception] = []

        def worker() -> None:
            try:
                secure_config._config_dir()
            except Exception as exc:  # the test asserts this list is empty
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert errors == []

    def test_tolerates_a_creator_between_check_and_mkdir(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        target = tmp_path / "TanCat"
        target.mkdir()  # a racing worker already created it
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setattr(secure_config, "_restrict_to_owner", lambda _path: None)

        original_exists = Path.exists

        def missing_to_the_parent(self: Path) -> bool:
            if self == target:
                return False  # the parent looked before the other worker created it
            return original_exists(self)

        monkeypatch.setattr(Path, "exists", missing_to_the_parent)

        assert secure_config._config_dir() == target


class TestSaveAndLoadKey:
    """Integration tests for save_key / load_key / delete_key."""

    @pytest.fixture(autouse=True)
    def _isolate_config(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Redirect config storage to a temp directory."""
        self._tmp_config = tmp_path / "config.enc"
        monkeypatch.setattr("src.secure_config._config_path", lambda: self._tmp_config)
        monkeypatch.setattr("src.secure_config._config_dir", lambda: tmp_path)
        # Ensure clean state
        if self._tmp_config.exists():
            self._tmp_config.unlink()

    def test_save_and_load_key(self) -> None:
        save_key("openai", "sk-test-key-1234")
        result = load_key("openai")
        assert result == "sk-test-key-1234"

    def test_load_nonexistent_key_returns_none(self) -> None:
        result = load_key("nonexistent")
        assert result is None

    def test_load_key_from_empty_config_returns_none(self) -> None:
        """Even with an empty config file, loading a missing key returns None."""
        # Create empty config
        _save_config({"version": 1, "keys": {}})
        result = load_key("nonexistent")
        assert result is None

    def test_delete_key_removes_it(self) -> None:
        save_key("openai", "sk-delete-me")
        delete_key("openai")
        assert load_key("openai") is None

    def test_delete_nonexistent_key_does_not_raise(self) -> None:
        delete_key("nonexistent")  # Should not raise

    def test_list_stored_providers(self) -> None:
        save_key("openai", "key1")
        save_key("ollama", "key2")
        providers = list_stored_providers()
        assert sorted(providers) == ["ollama", "openai"]

    def test_list_empty_when_no_keys(self) -> None:
        assert list_stored_providers() == []

    def test_overwrite_existing_key(self) -> None:
        save_key("openai", "original")
        save_key("openai", "updated")
        assert load_key("openai") == "updated"

    def test_key_not_readable_on_different_machine(self) -> None:
        """If decryption fails (e.g. key derivation changes), load should return None."""
        save_key("openai", "secret")
        # Corrupt the file
        self._tmp_config.write_bytes(b"garbage-data")
        result = load_key("openai")
        assert result is None

    def test_multiple_providers_independent(self) -> None:
        save_key("openai", "openai-key")
        save_key("ollama", "ollama-key")
        assert load_key("openai") == "openai-key"
        assert load_key("ollama") == "ollama-key"
        delete_key("openai")
        assert load_key("openai") is None
        assert load_key("ollama") == "ollama-key"

    def test_special_characters_in_key(self) -> None:
        key = "sk-!@#$%^&*()_+-=[]{}|;':\",./<>?`~"
        save_key("openai", key)
        assert load_key("openai") == key

    def test_empty_key_is_stored_and_retrieved(self) -> None:
        save_key("openai", "")
        assert load_key("openai") == ""


class TestResolveKey:
    """Tests for the resolve_key priority chain."""

    @pytest.fixture(autouse=True)
    def _isolate(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self._tmp_config = tmp_path / "config.enc"
        monkeypatch.setattr("src.secure_config._config_path", lambda: self._tmp_config)
        monkeypatch.setattr("src.secure_config._config_dir", lambda: tmp_path)
        if self._tmp_config.exists():
            self._tmp_config.unlink()
        # Clear any env var interference
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("OLLAMA_API_KEY", raising=False)

    def test_resolve_from_env_var(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "env-key-123")
        result = resolve_key("openai")
        assert result == "env-key-123"

    def test_resolve_from_encrypted_storage_fallback(self) -> None:
        save_key("openai", "stored-key-456")
        result = resolve_key("openai")
        assert result == "stored-key-456"

    def test_env_takes_priority_over_stored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "env-priority")
        save_key("openai", "stored-ignored")
        result = resolve_key("openai")
        assert result == "env-priority"

    def test_resolve_returns_none_when_no_source(self) -> None:
        result = resolve_key("openai")
        assert result is None

    def test_resolve_unknown_provider_returns_none(self) -> None:
        """Providers without mapped env vars still check storage."""
        result = resolve_key("unknown-provider")
        assert result is None

    def test_openai_local_uses_same_env_var(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "shared-key")
        assert resolve_key("openai-local") == "shared-key"


class TestFernetHelper:
    """Tests for the Fernet helper functions."""

    def test_get_fernet_returns_fernet_instance(self) -> None:
        fernet = _get_fernet()
        assert fernet is not None
        # Verify it can encrypt/decrypt
        encrypted = fernet.encrypt(b"test")
        decrypted = fernet.decrypt(encrypted)
        assert decrypted == b"test"


class TestLoadSaveConfigInternals:
    """Tests for the internal _load_config / _save_config functions."""

    @pytest.fixture(autouse=True)
    def _isolate(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self._tmp_config = tmp_path / "config.enc"
        monkeypatch.setattr("src.secure_config._config_path", lambda: self._tmp_config)
        monkeypatch.setattr("src.secure_config._config_dir", lambda: tmp_path)
        if self._tmp_config.exists():
            self._tmp_config.unlink()

    def test_load_returns_default_when_no_file(self) -> None:
        config = _load_config()
        assert config == {"version": 1, "keys": {}}

    def test_save_and_load_roundtrip(self) -> None:
        original = {"version": 1, "keys": {"openai": "encrypted-blob"}}
        _save_config(original)
        loaded = _load_config()
        assert loaded == original

    def test_load_handles_corrupt_file_gracefully(self) -> None:
        self._tmp_config.write_bytes(b"not-valid-encrypted-data")
        config = _load_config()
        assert config == {"version": 1, "keys": {}}


class TestWeOnlyLockWhatWeCreated:
    """t-1472: locking somebody else's folder locked a buyer out of their licence.

    A buyer who makes the data folder themselves and saves their signed licence there before
    the first run had the first run replace the folder's inherited ACLs - after which
    the account could neither read nor replace the licence, and the product fell back
    to Free. The rule is now: the ACL change applies only to a directory this process
    created.
    """

    def test_a_pre_existing_config_dir_is_left_alone(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        target = tmp_path / "TanCat"
        target.mkdir()  # the buyer's folder, created outside our process
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        locked: list[Path] = []
        monkeypatch.setattr(secure_config, "_restrict_to_owner", lambda path: locked.append(path))

        assert secure_config._config_dir() == target
        assert locked == [], "a directory we did not create must never be re-permissioned"

    def test_a_directory_we_create_is_still_locked(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        locked: list[Path] = []
        monkeypatch.setattr(secure_config, "_restrict_to_owner", lambda path: locked.append(path))

        created = secure_config._config_dir()
        assert locked == [created], "the folder we create is still owner-only"

    def test_a_licence_saved_before_the_first_run_still_works(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The buyer's sequence, end to end: make the folder, activate, run."""
        import json

        from src.licensing import entitlement

        home = tmp_path / "home"
        config = home / "TanCat"
        config.mkdir(parents=True)  # pre-created by the buyer, not by us

        monkeypatch.setattr(Path, "home", lambda: home)
        monkeypatch.setenv("LOCALAPPDATA", str(home))
        monkeypatch.delenv("TANCAT_LICENCE_FILE", raising=False)

        licence = config / "licence.json"
        licence.write_text(
            json.dumps(
                {
                    "key": "00000-00000-00000-00000-00000",
                    "instance_id": "lki_testinstance000000000000",
                    "instance_name": "this machine",
                    "status": "active",
                    "created_at": "2026-11-01T00:00:00+00:00",
                    "expires_at": "",
                    "activation_limit": 1,
                    "last_checked": "2026-11-01T00:00:00+00:00",
                }
            ),
            encoding="utf-8",
        )

        # The first run reaches the config dir (through the licence path) and must
        # leave the buyer's folder and file exactly as they were.
        state = entitlement.resolve()
        assert state.source == "activated"
        assert licence.read_text(encoding="utf-8"), "the licence file must still be readable"
        assert licence.is_file()
        # And it can be replaced in place.
        licence.write_text(licence.read_text(encoding="utf-8"), encoding="utf-8")


class TestAPermissionFailureIsExplained:
    """t-1472: an errno is not an instruction."""

    def test_a_permission_error_names_the_fix_in_words(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.licensing import entitlement

        licence = tmp_path / "licence.json"
        licence.write_text("{}", encoding="utf-8")
        monkeypatch.setenv("TANCAT_LICENCE_FILE", str(licence))

        original = Path.read_text

        def read_text_denied(self: Path, *args: Any, **kwargs: Any) -> str:
            if self == licence:
                raise PermissionError(13, "Permission denied", str(self))
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text_denied)

        result = entitlement.load_licence()
        assert result[0] is None
        problem = result[2]
        assert "no permission" in problem
        assert "activate the key again" in problem
        assert "Errno" not in problem, "an errno is not an instruction"
