"""Lifecycle management for the generator-owned Nginx configuration file.

Only the dedicated file is ever written or removed. Existing Nginx vhosts are
never edited. Every mutation is validated with nginx -t and rolled back if
validation or reload fails.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from .settings import NGINX, NGINX_CONFIG_DIR, SYSTEMCTL

MANAGED_MARKER = "# Managed by mihomo-sub-generator. Do not edit."
DEFAULT_CONFIG_DIR = NGINX_CONFIG_DIR


def _run(command: list[str], *, timeout: int = 30,
         runner: Callable[..., subprocess.CompletedProcess] = subprocess.run
         ) -> subprocess.CompletedProcess:
    return runner(command, check=False, capture_output=True, text=True, timeout=timeout)


def _detail(result: subprocess.CompletedProcess) -> str:
    value = (result.stderr or result.stdout or "command failed").strip()
    return value.splitlines()[-1] if value else "command failed"


def validate_managed_path(path: Path, config_dir: Path = DEFAULT_CONFIG_DIR) -> Path:
    """Accept only a direct child of the configured Nginx conf.d directory."""
    path = Path(path)
    config_dir = Path(config_dir)
    if not path.is_absolute() or path.parent != config_dir or path.suffix != ".conf":
        raise ValueError("Managed Nginx config must be a .conf file directly inside conf.d")
    if path.name in {"nginx.conf", "default.conf"}:
        raise ValueError("Refusing a reserved Nginx configuration filename")
    return path


def _read_managed(path: Path) -> tuple[str, int]:
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"Managed Nginx config is not a regular file: {path}")
    content = path.read_text(encoding="utf-8")
    if MANAGED_MARKER not in content:
        raise RuntimeError(f"Refusing to modify a file without the generator marker: {path}")
    return content, path.stat().st_mode & 0o777


def _write_atomic(path: Path, content: str, mode: int = 0o644) -> None:
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        temporary.unlink(missing_ok=True)
        raise


class NginxConfigManager:
    """Create, update and remove one generator-owned Nginx config."""

    def __init__(
        self,
        *,
        nginx: str = NGINX,
        systemctl: str = SYSTEMCTL,
        config_dir: Path = DEFAULT_CONFIG_DIR,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ) -> None:
        self.nginx = nginx
        self.systemctl = systemctl
        self.config_dir = Path(config_dir)
        self.runner = runner

    def _checked(self, command: list[str], *, timeout: int = 30) -> None:
        result = _run(command, timeout=timeout, runner=self.runner)
        if result.returncode != 0:
            raise RuntimeError(_detail(result))

    def _validate_and_reload(self) -> None:
        self._checked([self.nginx, "-t"])
        active = _run(
            [self.systemctl, "is-active", "--quiet", "nginx"],
            runner=self.runner,
        ).returncode == 0
        if active:
            self._checked([self.systemctl, "reload", "nginx"])

    def install(self, path: Path, content: str) -> Path:
        path = validate_managed_path(path, self.config_dir)
        if MANAGED_MARKER not in content:
            raise ValueError("Generated Nginx config is missing its ownership marker")
        if path.exists() or path.is_symlink():
            raise RuntimeError(f"Refusing to overwrite an existing Nginx path: {path}")
        if not self.config_dir.is_dir():
            raise RuntimeError(f"Nginx config directory does not exist: {self.config_dir}")
        _write_atomic(path, content)
        try:
            self._validate_and_reload()
        except Exception:
            path.unlink(missing_ok=True)
            # Verify that rollback restored a valid configuration. Do not
            # reload a broken or unrelated Nginx configuration.
            self._checked([self.nginx, "-t"])
            raise
        return path

    def update(self, path: Path, content: str) -> Path:
        path = validate_managed_path(path, self.config_dir)
        if MANAGED_MARKER not in content:
            raise ValueError("Generated Nginx config is missing its ownership marker")
        previous, previous_mode = _read_managed(path)
        _write_atomic(path, content, previous_mode)
        try:
            self._validate_and_reload()
        except Exception:
            _write_atomic(path, previous, previous_mode)
            self._checked([self.nginx, "-t"])
            raise
        return path

    def remove(self, path: Path) -> bool:
        path = validate_managed_path(path, self.config_dir)
        if not path.exists() and not path.is_symlink():
            return False
        previous, previous_mode = _read_managed(path)

        # Nginx may have been deliberately removed by the administrator.
        # Ownership was verified above, so remove only this file without
        # attempting a config test or service reload that cannot be performed.
        if not Path(self.nginx).is_file() or not os.access(self.nginx, os.X_OK):
            path.unlink()
            return True

        path.unlink()
        try:
            self._validate_and_reload()
        except Exception:
            _write_atomic(path, previous, previous_mode)
            self._checked([self.nginx, "-t"])
            raise
        return True
