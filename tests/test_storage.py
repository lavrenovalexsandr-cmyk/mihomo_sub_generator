import os

import pytest
from cryptography.fernet import Fernet, InvalidToken

from app import storage


def configure_store(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "private" / "app.sqlite3")
    monkeypatch.setattr(storage, "KEY", Fernet.generate_key().decode("ascii"))


def test_save_and_read_panel_settings_with_encrypted_password(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    config = {
        "base_url": "https://panel.example.net/",
        "api_path": "/panel/api",
        "username": "admin",
        "password": "panel-password",
    }

    storage.save_panel(config)
    assert storage.get_panel() == config

    raw_database = storage.DB_PATH.read_bytes()
    assert b"panel-password" not in raw_database
    assert b"admin" in raw_database


def test_get_panel_returns_none_before_first_save(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    assert storage.get_panel() is None


def test_saved_password_cannot_be_decrypted_with_a_different_key(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    storage.save_panel({
        "base_url": "https://panel.example.net/",
        "api_path": "/panel/api",
        "username": "admin",
        "password": "panel-password",
    })

    monkeypatch.setattr(storage, "KEY", Fernet.generate_key().decode("ascii"))
    with pytest.raises(RuntimeError, match="Cannot decrypt"):
        storage.get_panel()


def test_invalid_encryption_key_is_reported(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    monkeypatch.setattr(storage, "KEY", "not-a-fernet-key")
    with pytest.raises(RuntimeError, match="invalid"):
        storage.save_panel({
            "base_url": "https://panel.example.net/",
            "api_path": "/panel/api",
            "username": "admin",
            "password": "panel-password",
        })


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_database_and_parent_directory_have_restrictive_permissions(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    storage.save_panel({
        "base_url": "https://panel.example.net/",
        "api_path": "/panel/api",
        "username": "admin",
        "password": "panel-password",
    })
    assert storage.DB_PATH.stat().st_mode & 0o777 == 0o600
    assert storage.DB_PATH.parent.stat().st_mode & 0o777 == 0o700


def test_save_panel_replaces_existing_configuration(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    first = {
        "base_url": "https://first.example.net/",
        "api_path": "/panel/api",
        "username": "first",
        "password": "first-password",
    }
    second = {
        "base_url": "https://second.example.net/",
        "api_path": "/api",
        "username": "second",
        "password": "second-password",
    }

    storage.save_panel(first)
    storage.save_panel(second)

    assert storage.get_panel() == second
    with storage.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM panel_config").fetchone()[0] == 1


def test_save_panel_requires_encryption_key(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    monkeypatch.setattr(storage, "KEY", "")
    with pytest.raises(RuntimeError, match="APP_ENCRYPTION_KEY is not configured"):
        storage.save_panel({
            "base_url": "https://panel.example.net/",
            "api_path": "/panel/api",
            "username": "admin",
            "password": "panel-password",
        })


def test_unicode_panel_password_round_trips(monkeypatch, tmp_path):
    configure_store(monkeypatch, tmp_path)
    config = {
        "base_url": "https://panel.example.net/",
        "api_path": "/panel/api",
        "username": "admin",
        "password": "пароль-секрет-🔐",
    }
    storage.save_panel(config)
    assert storage.get_panel() == config
