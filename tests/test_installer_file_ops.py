from __future__ import annotations

import os
import stat

import pytest

from scripts.installer.file_ops import atomic_write_text, write_new_text


def test_write_new_text_creates_file_with_requested_mode_and_owner(tmp_path):
    path = tmp_path / "new.conf"

    write_new_text(path, "initial\\n", 0o640, os.getuid(), os.getgid())

    assert path.read_text(encoding="utf-8") == "initial\\n"
    metadata = path.stat()
    assert stat.S_IMODE(metadata.st_mode) == 0o640
    assert metadata.st_uid == os.getuid()
    assert metadata.st_gid == os.getgid()


def test_write_new_text_never_overwrites_existing_file(tmp_path):
    path = tmp_path / "existing.conf"
    path.write_text("keep me", encoding="utf-8")

    with pytest.raises(FileExistsError):
        write_new_text(path, "replacement", 0o600, os.getuid(), os.getgid())

    assert path.read_text(encoding="utf-8") == "keep me"


def test_atomic_write_text_replaces_file_and_applies_mode(tmp_path):
    path = tmp_path / "managed.conf"
    path.write_text("old", encoding="utf-8")

    atomic_write_text(path, "new\\n", 0o600, fsync_directory=True)

    assert path.read_text(encoding="utf-8") == "new\\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sorted(item.name for item in tmp_path.iterdir()) == ["managed.conf"]
