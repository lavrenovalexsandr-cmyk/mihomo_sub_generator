"""Small SQLite store. The 3x-ui API token is encrypted at rest with Fernet."""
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
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(panel_config)")}

    if columns and "api_token_encrypted" not in columns:
        # Preserve panel address, but discard obsolete username/password credentials.
        conn.execute("ALTER TABLE panel_config RENAME TO panel_config_legacy")
        conn.execute(
            """CREATE TABLE panel_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                base_url TEXT NOT NULL,
                api_path TEXT NOT NULL,
                api_token_encrypted BLOB
            )"""
        )
        conn.execute(
            """INSERT INTO panel_config (id, base_url, api_path, api_token_encrypted)
               SELECT id, base_url, api_path, NULL FROM panel_config_legacy"""
        )
        conn.execute("DROP TABLE panel_config_legacy")
    elif not columns:
        conn.execute(
            """CREATE TABLE panel_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                base_url TEXT NOT NULL,
                api_path TEXT NOT NULL,
                api_token_encrypted BLOB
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
    token = str(config["api_token"]).strip()
    if not token:
        raise ValueError("3x-ui API token must not be empty")
    encrypted = _fernet().encrypt(token.encode("utf-8"))
    conn = connect()
    try:
        conn.execute(
            """INSERT INTO panel_config
               (id, base_url, api_path, api_token_encrypted)
               VALUES (1, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 base_url=excluded.base_url,
                 api_path=excluded.api_path,
                 api_token_encrypted=excluded.api_token_encrypted""",
            (config["base_url"], config["api_path"], encrypted),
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

    token = ""
    if row["api_token_encrypted"] is not None:
        try:
            token = _fernet().decrypt(row["api_token_encrypted"]).decode("utf-8")
        except InvalidToken as exc:
            raise RuntimeError("Cannot decrypt stored 3x-ui API token; check APP_ENCRYPTION_KEY") from exc
    return {"base_url": row["base_url"], "api_path": row["api_path"], "api_token": token}
