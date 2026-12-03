"""Small SQLite store. Panel passwords are encrypted at rest with Fernet."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

DB_PATH = Path(os.getenv("APP_DATABASE_PATH", "data/app.sqlite3"))
KEY = os.getenv("APP_ENCRYPTION_KEY", "")


def _fernet() -> Fernet:
    if not KEY:
        raise RuntimeError("APP_ENCRYPTION_KEY is not configured")
    try:
        return Fernet(KEY.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise RuntimeError("APP_ENCRYPTION_KEY is invalid") from exc


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS panel_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            base_url TEXT NOT NULL,
            api_path TEXT NOT NULL,
            username TEXT NOT NULL,
            password_encrypted BLOB NOT NULL
        )"""
    )
    conn.commit()
    try:
        os.chmod(DB_PATH.parent, 0o700)
        os.chmod(DB_PATH, 0o600)
    except OSError:
        pass
    return conn


def save_panel(config: dict) -> None:
    encrypted = _fernet().encrypt(config["password"].encode("utf-8"))
    conn = connect()
    try:
        conn.execute(
            """INSERT INTO panel_config
               (id, base_url, api_path, username, password_encrypted)
               VALUES (1, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 base_url=excluded.base_url,
                 api_path=excluded.api_path,
                 username=excluded.username,
                 password_encrypted=excluded.password_encrypted""",
            (config["base_url"], config["api_path"], config["username"], encrypted),
        )
        conn.commit()
    finally:
        conn.close()


def get_panel() -> dict | None:
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM panel_config WHERE id=1").fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    try:
        password = _fernet().decrypt(row["password_encrypted"]).decode("utf-8")
    except InvalidToken as exc:
        raise RuntimeError("Cannot decrypt stored panel password; check APP_ENCRYPTION_KEY") from exc
    return {
        "base_url": row["base_url"],
        "api_path": row["api_path"],
        "username": row["username"],
        "password": password,
    }
