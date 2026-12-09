"""Complete removal of a Mihomo Subscription Generator installation."""
from __future__ import annotations

# pwd/grp remain imported here so existing tests and callers can patch the
# standard-library account lookups used by removal_ops.
import grp
import os
import pwd
import subprocess
from pathlib import Path
from typing import Callable

from .state import load_state
from .console import success, warning
from .nginx_config import NginxConfigManager, validate_managed_path, MANAGED_MARKER
from .removal_ops import (
    reload_systemd,
    remove_path as _remove_path,
    remove_system_account,
    run_command as _run,
    stop_and_disable_units,
)
from .settings import (
    APP_NAME, CONFIG_DIR, DEPLOY_HOOK, GROUPDEL, INSTALL_DIR, LE_CONFIG_DIR,
    LE_LOGS_DIR, LE_WORK_DIR, NGINX, NGINX_CONFIG_DIR, NGINX_MANAGED_CONFIGS,
    RENEW_SERVICE, RENEW_TIMER, STATE_DIR, STATE_FILE, SYSTEMCTL, UNIT_FILE,
    USERDEL, WEBROOT,
)

NGINX_CONFIGS = NGINX_MANAGED_CONFIGS


def _validate_managed_files() -> None:
    if not STATE_FILE.is_file():
        raise RuntimeError(
            f"Installer state was not found at {STATE_FILE}; refusing an unsafe removal"
        )
    # Do not let a replaced product root redirect recursive deletion outside
    # the paths created by this installer.
    for root in (STATE_DIR, CONFIG_DIR):
        if root.is_symlink() or (root.exists() and os.path.ismount(root)):
            raise RuntimeError(f"Refusing to remove a symlink or mount point: {root}")
    for directory in (INSTALL_DIR, LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR, WEBROOT):
        if directory.exists() and not directory.is_symlink() and os.path.ismount(directory):
            raise RuntimeError(f"Refusing to recursively remove a mount point: {directory}")

    # A valid state file identifies this product installation and its owned resources.
    state = load_state(STATE_FILE)

    if UNIT_FILE.exists():
        unit = UNIT_FILE.read_text(encoding="utf-8")
        if (
            f"WorkingDirectory={INSTALL_DIR}" not in unit
            or f"User={APP_NAME}" not in unit
        ):
            raise RuntimeError(
                f"Existing systemd unit does not match this application: {UNIT_FILE}"
            )

    managed_paths = (
        (Path(state.nginx_config_file),)
        if state.nginx_config_file
        else NGINX_CONFIGS
    )
    for path in managed_paths:
        if path.exists() or path.is_symlink():
            validate_managed_path(path, NGINX_CONFIG_DIR)
            if path.is_symlink() or not path.is_file():
                raise RuntimeError(f"Refusing to remove a non-regular Nginx path: {path}")
            content = path.read_text(encoding="utf-8")
            if MANAGED_MARKER not in content:
                raise RuntimeError(
                    f"Refusing to remove an Nginx file without the application marker: {path}"
                )


def remove_installation(
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> list[str]:
    """Remove the application and only its explicitly managed resources.

    Nginx itself (package and service), unrelated virtual hosts, the stock
    default-site symlink, firewall rules and system Python packages are left
    untouched.
    """
    _validate_managed_files()
    state = load_state(STATE_FILE)
    warnings: list[str] = []

    # Stop active units and disable enabled units before deleting their files.
    managed_units = (
        (f"{APP_NAME}.service", UNIT_FILE, True),
        (RENEW_TIMER.name, RENEW_TIMER, True),
        (RENEW_SERVICE.name, RENEW_SERVICE, False),
    )
    stop_and_disable_units(
        managed_units, runner=runner, systemctl=SYSTEMCTL
    )

    # Remove only the exact Nginx config recorded by this installation.
    # Older state files did not record the path; retain a bounded legacy fallback.
    managed_paths = (
        (Path(state.nginx_config_file),)
        if state.nginx_config_file
        else NGINX_CONFIGS
    )
    manager = NginxConfigManager(nginx=NGINX, systemctl=SYSTEMCTL, config_dir=NGINX_CONFIG_DIR, runner=runner)
    for path in managed_paths:
        # A missing owned config is normal (for example, Nginx was removed
        # separately). NginxConfigManager.remove() returns False and removal
        # continues; an existing unowned or unsafe path still raises.
        manager.remove(path)

    _remove_path(DEPLOY_HOOK)
    _remove_path(RENEW_SERVICE)
    _remove_path(RENEW_TIMER)
    _remove_path(UNIT_FILE)

    systemd_warning = reload_systemd(runner=runner, systemctl=SYSTEMCTL)
    if systemd_warning:
        warnings.append(systemd_warning)

    # These directories are exclusively allocated to this application's Certbot
    # installation; certificates are removed locally, not revoked at Let's Encrypt.
    for path in (LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR, WEBROOT):
        _remove_path(path)

    for path in (INSTALL_DIR, STATE_DIR, CONFIG_DIR):
        _remove_path(path)

    warnings.extend(
        remove_system_account(
            APP_NAME, userdel=USERDEL, groupdel=GROUPDEL, runner=runner
        )
    )

    success("Mihomo Subscription Generator has been removed.")
    print("Application, database, generated files, configuration and local certificates were deleted.")
    print("Nginx package and service, all unrelated Nginx configuration, firewall rules and system packages were preserved.")
    if warnings:
        warning("Removal completed with warnings:")
        for message in warnings:
            warning(f"  - {message}")
    return warnings
