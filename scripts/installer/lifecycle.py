#!/usr/bin/env python3
"""Guarded reinstall and uninstall operations for the VPS installer."""
from __future__ import annotations

import grp
import os
import pwd
import shutil
import stat
import subprocess
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import core


def _run(command: list[str], timeout: int = 120) -> None:
    subprocess.run(command, check=True, capture_output=True, text=True, timeout=timeout)


def _require_real_directory(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        raise RuntimeError(f"Unsafe or missing installation directory: {path}")


def _load_verified_state():
    _require_real_directory(core.CONFIG_DIR)
    if core.STATE_FILE.is_symlink() or not core.STATE_FILE.is_file():
        raise RuntimeError("Installer state is missing or is not a regular file")
    info = core.STATE_FILE.stat()
    if info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o077:
        raise RuntimeError("Installer state ownership or permissions changed; refusing lifecycle operation")
    from .state import load_state
    state = load_state(core.STATE_FILE)
    _require_real_directory(core.INSTALL_DIR)
    _require_real_directory(core.STATE_DIR)
    if core.ENV_FILE.is_symlink() or not core.ENV_FILE.is_file():
        raise RuntimeError("Application environment file is missing or unsafe")
    env_info = core.ENV_FILE.stat()
    if env_info.st_uid != 0 or stat.S_IMODE(env_info.st_mode) & 0o007:
        raise RuntimeError("Application environment ownership or permissions changed")
    if core.UNIT_FILE.is_symlink() or not core.UNIT_FILE.is_file():
        raise RuntimeError("Managed systemd unit is missing or unsafe")
    expected = core.render_service(state.internal_port, state.ui_path.rstrip("/"))
    if core.UNIT_FILE.read_text(encoding="utf-8") != expected:
        raise RuntimeError("systemd unit differs from the installer-managed version; refusing to overwrite manual changes")
    try:
        account = pwd.getpwnam(core.SERVICE_USER)
        group = grp.getgrnam(core.SERVICE_GROUP)
    except KeyError as exc:
        raise RuntimeError("Dedicated service account or group is missing") from exc
    if account.pw_gid != group.gr_gid:
        raise RuntimeError("Dedicated service account/group relationship changed")
    return state, account, group


def _backup_paths(paths: list[Path], label: str) -> Path:
    root = Path("/var/backups/mihomo-sub-generator")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = root / f"{label}-{stamp}"
    target.mkdir(mode=0o700)
    for path in paths:
        if path.exists() or path.is_symlink():
            if path.is_symlink():
                raise RuntimeError(f"Refusing to back up symlink: {path}")
            destination = target / path.as_posix().lstrip("/")
            destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if path.is_dir():
                shutil.copytree(path, destination, symlinks=True)
            else:
                shutil.copy2(path, destination)
    return target


def _restore_nginx_if_managed(state) -> None:
    if not state.nginx_server_file and not state.nginx_include_file:
        return
    if not state.nginx_server_file or state.nginx_include_file != str(core_nginx.ROUTE_FILE):
        raise RuntimeError("Nginx metadata is incomplete or points outside the managed route; refusing removal")
    server = Path(state.nginx_server_file)
    nginx_root = Path("/etc/nginx").resolve()
    if not server.is_absolute() or not server.resolve().is_relative_to(nginx_root):
        raise RuntimeError("Recorded Nginx server file is outside /etc/nginx; refusing removal")
    backup = core_nginx.BACKUP_FILE
    route = core_nginx.ROUTE_FILE
    if server.is_symlink() or not server.is_file() or backup.is_symlink() or not backup.is_file():
        raise RuntimeError("Managed Nginx server file or backup is missing/unsafe; refusing removal")
    if route.is_symlink() or not route.is_file():
        raise RuntimeError("Managed Nginx route file is missing/unsafe; refusing removal")
    expected_route = core_nginx._route_config(state.internal_port, state.ui_path)
    if route.read_text(encoding="utf-8") != expected_route:
        raise RuntimeError("Managed Nginx route was edited manually; refusing to remove it")
    current = server.read_text(encoding="utf-8")
    original = backup.read_text(encoding="utf-8")
    insertion = f"\n    {core_nginx.MARKER}\n    include {core_nginx.ROUTE_FILE};\n"
    if current.count(insertion) != 1 or current.replace(insertion, "", 1) != original:
        raise RuntimeError("Nginx server configuration changed after installation; refusing to overwrite manual edits")

    metadata = server.stat()
    fd, temporary_name = tempfile.mkstemp(prefix=f".{server.name}.restore.", dir=server.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(original)
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(temporary, metadata.st_uid, metadata.st_gid)
        os.chmod(temporary, stat.S_IMODE(metadata.st_mode))
        os.replace(temporary, server)
        try:
            core_nginx.run_command([core_nginx.NGINX, "-t"], timeout=30, capture_output=True)
            core_nginx.run_command([core_nginx.SYSTEMCTL, "reload", "nginx"], timeout=30, capture_output=True)
        except Exception:
            rollback_fd, rollback_name = tempfile.mkstemp(prefix=f".{server.name}.rollback.", dir=server.parent)
            with os.fdopen(rollback_fd, "w", encoding="utf-8") as stream:
                stream.write(current)
                stream.flush()
                os.fsync(stream.fileno())
            os.chown(rollback_name, metadata.st_uid, metadata.st_gid)
            os.chmod(rollback_name, stat.S_IMODE(metadata.st_mode))
            os.replace(rollback_name, server)
            raise
    finally:
        temporary.unlink(missing_ok=True)

    route.unlink()
    core_nginx.NGINX_MANAGED_DIR.rmdir()
    backup.unlink()


def _remove_account() -> None:
    subprocess.run(["/usr/sbin/userdel", core.SERVICE_USER], check=False,
                   capture_output=True, text=True, timeout=30)
    try:
        grp.getgrnam(core.SERVICE_GROUP)
    except KeyError:
        return
    subprocess.run(["/usr/sbin/groupdel", core.SERVICE_GROUP], check=True,
                   capture_output=True, text=True, timeout=30)


def remove_installation(*, keep_data: bool) -> Path:
    """Remove managed runtime only after backup and all safety checks pass."""
    state, _account, _group = _load_verified_state()
    backup_paths = [core.INSTALL_DIR, core.STATE_DIR, core.CONFIG_DIR, core.UNIT_FILE]
    if state.nginx_server_file:
        backup_paths.extend([Path(state.nginx_server_file), core_nginx.NGINX_MANAGED_DIR])
    backup = _backup_paths(backup_paths, "uninstall")
    _run([core.SYSTEMCTL, "stop", f"{core.SERVICE_NAME}.service"], 60)
    try:
        # If Nginx cannot be restored safely, restart the app and leave its
        # files, unit, account and persistent data intact.
        _restore_nginx_if_managed(state)
    except Exception:
        subprocess.run([core.SYSTEMCTL, "start", f"{core.SERVICE_NAME}.service"],
                       check=False, capture_output=True, text=True, timeout=60)
        raise
    _run([core.SYSTEMCTL, "disable", f"{core.SERVICE_NAME}.service"], 60)
    _run([core.SYSTEMCTL, "daemon-reload"])
    core.UNIT_FILE.unlink()
    shutil.rmtree(core.INSTALL_DIR)
    if not keep_data:
        shutil.rmtree(core.STATE_DIR)
        shutil.rmtree(core.CONFIG_DIR)
    _remove_account()
    return backup


def reinstall_installation(source_dir: Path) -> Path:
    """Replace application code and venv while preserving all persistent state."""
    state, account, _group = _load_verified_state()
    source_dir = source_dir.resolve()
    if (not (source_dir / "app" / "main.py").is_file()
            or not (source_dir / "requirements.txt").is_file()
            or not (source_dir / "templates" / "by_Lavrenov.yaml").is_file()):
        raise RuntimeError("Source directory is incomplete; reinstall was not started")
    backup = _backup_paths([core.INSTALL_DIR, core.STATE_DIR, core.CONFIG_DIR, core.UNIT_FILE], "reinstall")
    _run([core.SYSTEMCTL, "stop", f"{core.SERVICE_NAME}.service"], 60)
    try:
        # User-managed templates are persistent configuration and are never
        # replaced during a reinstall.
        for name in ("app",):
            destination = core.INSTALL_DIR / name
            if destination.is_symlink() or not destination.is_dir():
                raise RuntimeError(f"Unsafe managed application path: {destination}")
            shutil.rmtree(destination)
        shutil.copytree(source_dir / "app", core.INSTALL_DIR / "app", ignore=core.IGNORED_SOURCE)
        shutil.copy2(source_dir / "requirements.txt", core.INSTALL_DIR / "requirements.txt")
        for path in (core.INSTALL_DIR / "app", core.INSTALL_DIR / "requirements.txt"):
            if path.is_dir():
                for child in path.rglob("*"):
                    if child.is_symlink():
                        raise RuntimeError(f"Source contains an unexpected symlink: {child}")
                    if child.is_file():
                        os.chown(child, 0, 0)
                        os.chmod(child, 0o644)
                    elif child.is_dir():
                        os.chown(child, 0, 0)
                        os.chmod(child, 0o755)
            else:
                os.chown(path, 0, 0)
                os.chmod(path, 0o644)

        venv_dir = core.INSTALL_DIR / ".venv"
        if venv_dir.is_symlink() or not venv_dir.is_dir():
            raise RuntimeError("Existing virtual environment is missing or unsafe")
        shutil.rmtree(venv_dir)
        core._create_venv_and_install_requirements()
        core._validate_service_entrypoint()
        _run([core.SYSTEMCTL, "start", f"{core.SERVICE_NAME}.service"], 60)
        _run([core.SYSTEMCTL, "is-active", "--quiet", f"{core.SERVICE_NAME}.service"], 15)
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{state.internal_port}/health", timeout=5) as response:
            if response.status != 200:
                raise RuntimeError("Reinstalled service failed its local health check")
    except Exception:
        # Restore the exact previous code and venv from the protected snapshot.
        saved = backup / core.INSTALL_DIR.as_posix().lstrip("/")
        if core.INSTALL_DIR.exists():
            shutil.rmtree(core.INSTALL_DIR)
        shutil.copytree(saved, core.INSTALL_DIR, symlinks=True)
        _run([core.SYSTEMCTL, "start", f"{core.SERVICE_NAME}.service"], 60)
        raise
    return backup


from . import nginx_shared as core_nginx
