"""Reusable application deployment operations.

This module contains filesystem, Python environment, systemd and health-check
operations that can be called independently from the interactive Install flow.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import venv
from pathlib import Path
from typing import Callable


IGNORED_SOURCE = shutil.ignore_patterns(
    ".git", ".venv", "venv", "__pycache__", "*.pyc", ".env", ".env.*",
    "data", "backups", ".pytest_cache", ".mypy_cache",
)


def write_new_file(path: Path, content: str, mode: int, uid: int, gid: int) -> None:
    """Create a new file exclusively and apply its final owner and mode."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, mode)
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


def create_service_directories(
    install_dir: Path,
    state_dir: Path,
    config_dir: Path,
    uid: int,
    gid: int,
    created_paths: list[Path],
) -> None:
    """Create the initial installation directories and register each for rollback."""
    for directory, mode, owner, group in (
        (install_dir, 0o755, 0, 0),
        (state_dir, 0o750, uid, gid),
        (state_dir / "generated", 0o700, uid, gid),
        (config_dir, 0o750, 0, gid),
    ):
        directory.mkdir(mode=mode, parents=False, exist_ok=False)
        created_paths.append(directory)
        os.chown(directory, owner, group)
        os.chmod(directory, mode)


def copy_application(source_dir: Path, install_dir: Path) -> None:
    """Copy application code, templates and requirements with service-safe modes."""
    shutil.copytree(source_dir / "app", install_dir / "app", ignore=IGNORED_SOURCE)
    shutil.copytree(source_dir / "templates", install_dir / "templates", ignore=IGNORED_SOURCE)
    shutil.copy2(source_dir / "requirements.txt", install_dir / "requirements.txt")

    for path in (install_dir / "app", install_dir / "templates", install_dir / "requirements.txt"):
        if path.is_dir():
            for child in path.rglob("*"):
                if child.is_file():
                    os.chown(child, 0, 0)
                    os.chmod(child, 0o644)
                elif child.is_dir():
                    os.chown(child, 0, 0)
                    os.chmod(child, 0o755)
        else:
            os.chown(path, 0, 0)
            os.chmod(path, 0o644)

    # copytree preserves source-root modes. The installer may run with umask 077.
    for directory in (install_dir / "app", install_dir / "templates"):
        os.chown(directory, 0, 0)
        os.chmod(directory, 0o755)


def create_virtual_environment(
    install_dir: Path,
    runner: Callable[..., subprocess.CompletedProcess],
    *,
    env_builder=None,
) -> None:
    """Create the application venv and install requirements with a safe umask."""
    builder = env_builder or venv.EnvBuilder
    original_umask = os.umask(0o022)
    try:
        venv_dir = install_dir / ".venv"
        builder(with_pip=True, clear=False, symlinks=True).create(venv_dir)
        pip = venv_dir / "bin" / "pip"
        runner(
            [str(pip), "install", "--disable-pip-version-check", "-r",
             str(install_dir / "requirements.txt")],
            timeout=900,
        )
    finally:
        os.umask(original_umask)


def start_service(
    systemctl: str,
    service_name: str,
    runner: Callable[..., subprocess.CompletedProcess],
    log: Callable[[str], None],
) -> None:
    """Reload systemd, enable/start the application and verify active state."""
    log("  Reload systemd manager configuration")
    runner([systemctl, "daemon-reload"])
    log("  Enable and start application service")
    runner([systemctl, "enable", "--now", f"{service_name}.service"], timeout=60)
    log("  Confirm systemd reports the service as active")
    runner([systemctl, "is-active", "--quiet", f"{service_name}.service"], timeout=15)


def wait_for_health(
    port: int,
    log: Callable[[str], None],
    *,
    urlopen=None,
    sleep=None,
) -> None:
    """Wait for the local application health endpoint, preserving Install logging."""
    open_url = urlopen or urllib.request.urlopen
    pause = sleep or time.sleep
    health_url = f"http://127.0.0.1:{port}/health"
    log(f"Stage 10/10: wait for local health endpoint (port {port})")
    for attempt in range(10):
        try:
            with open_url(health_url, timeout=3) as response:
                if response.status == 200:
                    log(f"  Health check passed on attempt {attempt + 1}/10 (HTTP {response.status})")
                    break
                log(f"  Health check attempt {attempt + 1}/10 returned HTTP {response.status}")
        except (OSError, urllib.error.URLError) as exc:
            log(f"  Health check attempt {attempt + 1}/10 failed: {exc.__class__.__name__}: {exc}")
            if attempt == 9:
                raise RuntimeError(
                    "Service is active but local /health did not respond after 10 attempts; "
                    f"last error: {exc.__class__.__name__}: {exc}"
                ) from exc
            pause(1)
    else:
        raise RuntimeError("Local application health check failed")
