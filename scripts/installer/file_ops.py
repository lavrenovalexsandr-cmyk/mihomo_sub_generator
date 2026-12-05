"""Shared safe text-file creation and atomic replacement helpers."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path


def write_new_text(path: Path, content: str, mode: int, uid: int, gid: int) -> None:
    """Create a text file without ever replacing an existing path."""
    path = Path(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(path, uid, gid)
        os.chmod(path, mode)
    except Exception:
        path.unlink(missing_ok=True)
        raise


def atomic_write_text(
    path: Path,
    content: str,
    mode: int = 0o644,
    *,
    uid: int | None = None,
    gid: int | None = None,
    preserve_metadata: bool = False,
    fsync_directory: bool = False,
) -> None:
    """Atomically replace a text file with explicit ownership and durability options."""
    path = Path(path)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        if preserve_metadata and path.exists():
            shutil.copystat(path, temporary)
        if uid is not None and gid is not None:
            os.fchown(fd, uid, gid)
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if fsync_directory:
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        temporary.unlink(missing_ok=True)
        raise
