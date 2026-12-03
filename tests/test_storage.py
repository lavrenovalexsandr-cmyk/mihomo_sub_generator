import os
import sqlite3

import pytest
from cryptography.fernet import Fernet

from app import storage


def configure_store(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "private" / "app.sqlite3")
    monkeypatch.setattr(storage, "KEY", Fernet.generate_key().decode("ascii"))


def panel_config(token="panel-api-token"):
    return {"base_url": "https://panel.example.net/", "api_path": "/panel/api", "api_token": token}


def test_save_and_read_panel_settings_with_encrypted_api_token(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    config = panel_config()
    storage.save_panel(config)
    assert storage.get_panel() == config
    assert b"panel-api-token" not in storage.DB_PATH.read_bytes()


def test_get_panel_returns_none_before_first_save(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    assert storage.get_panel() is None


def test_saved_token_cannot_be_decrypted_with_a_different_key(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    storage.save_panel(panel_config())
    monkeypatch.setattr(storage, "KEY", Fernet.generate_key().decode("ascii"))
    with pytest.raises(RuntimeError, match="Cannot decrypt"):
        storage.get_panel()


def test_invalid_encryption_key_is_reported(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    monkeypatch.setattr(storage, "KEY", "not-a-fernet-key")
    with pytest.raises(RuntimeError, match="invalid"):
        storage.save_panel(panel_config())


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_database_and_parent_directory_have_restrictive_permissions(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    storage.save_panel(panel_config())
    assert storage.DB_PATH.stat().st_mode & 0o777 == 0o600
    assert storage.DB_PATH.parent.stat().st_mode & 0o777 == 0o700


def test_save_panel_replaces_existing_configuration(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    first, second = panel_config("first-token"), panel_config("second-token")
    second["base_url"], second["api_path"] = "https://second.example.net/", "/api"
    storage.save_panel(first)
    storage.save_panel(second)
    assert storage.get_panel() == second
    with storage.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM panel_config").fetchone()[0] == 1


def test_save_panel_requires_encryption_key(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    monkeypatch.setattr(storage, "KEY", "")
    with pytest.raises(RuntimeError, match="APP_ENCRYPTION_KEY is not configured"):
        storage.save_panel(panel_config())


def test_empty_api_token_is_rejected(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="must not be empty"):
        storage.save_panel(panel_config("  "))


def test_legacy_password_database_is_migrated_and_old_credentials_are_dropped(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    db_path = storage.DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """CREATE TABLE panel_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            base_url TEXT NOT NULL,
            api_path TEXT NOT NULL,
            username TEXT NOT NULL,
            password_encrypted BLOB NOT NULL
        )"""
    )
    conn.execute(
        "INSERT INTO panel_config VALUES (1, ?, ?, ?, ?)",
        ("https://legacy.example.net/", "/panel/api", "old-admin", b"old-encrypted-password"),
    )
    conn.commit()
    conn.close()
    assert storage.get_panel() == {
        "base_url": "https://legacy.example.net/", "api_path": "/panel/api", "api_token": ""
    }
    with storage.connect() as migrated:
        columns = {row["name"] for row in migrated.execute("PRAGMA table_info(panel_config)")}
        assert columns == {"id", "base_url", "api_path", "api_token_encrypted"}
        tables = {row["name"] for row in migrated.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "panel_config_legacy" not in tables
