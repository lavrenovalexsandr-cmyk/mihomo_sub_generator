"""Complete removal of a Mihomo Subscription Generator installation."""
from __future__ import annotations

import grp
import os
import pwd
import shutil
import subprocess
from pathlib import Path
from typing import Callable

from .state import load_state

APP_NAME = "mihomo-sub-generator"
INSTALL_DIR = Path("/opt") / APP_NAME
STATE_DIR = Path("/var/lib") / APP_NAME
CONFIG_DIR = Path("/etc") / APP_NAME
STATE_FILE = CONFIG_DIR / "install.json"
UNIT_FILE = Path("/etc/systemd/system") / f"{APP_NAME}.service"
RENEW_SERVICE = Path("/etc/systemd/system") / f"{APP_NAME}-certbot-renew.service"
RENEW_TIMER = Path("/etc/systemd/system") / f"{APP_NAME}-certbot-renew.timer"
DEPLOY_HOOK = Path("/usr/local/sbin") / f"{APP_NAME}-cert-deploy"
LE_CONFIG_DIR = CONFIG_DIR / "letsencrypt"
LE_WORK_DIR = STATE_DIR / "letsencrypt-work"
LE_LOGS_DIR = STATE_DIR / "letsencrypt-logs"
WEBROOT = Path("/var/lib") / f"{APP_NAME}-acme"
NGINX_CONFIGS = (
    Path("/etc/nginx/conf.d/mihomo-sub-generator-ip.conf"),
    Path("/etc/nginx/conf.d/mihomo-sub-generator-domain.conf"),
)
DEFAULT_LINK = Path("/etc/nginx/sites-enabled/default")
DEFAULT_TARGET = Path("/etc/nginx/sites-available/default")
SYSTEMCTL = "/usr/bin/systemctl"
NGINX = "/usr/sbin/nginx"
USERDEL = "/usr/sbin/userdel"
GROUPDEL = "/usr/sbin/groupdel"


def _remove_path(path: Path) -> None:
    """Remove only the named path; never follow symlinks or cross mount points."""
    if path.is_symlink():
        path.unlink()
    elif path.exists():
        if os.path.ismount(path):
            raise RuntimeError(f"Refusing to recursively remove a mount point: {path}")
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


def _run(
    command: list[str],
    *,
    timeout: int = 60,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> subprocess.CompletedProcess:
    return runner(
        command, check=False, capture_output=True, text=True, timeout=timeout
    )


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

    # A valid state file identifies this product installation and its TLS mode.
    load_state(STATE_FILE)

    if UNIT_FILE.exists():
        unit = UNIT_FILE.read_text(encoding="utf-8")
        if (
            f"WorkingDirectory={INSTALL_DIR}" not in unit
            or f"User={APP_NAME}" not in unit
        ):
            raise RuntimeError(
                f"Existing systemd unit does not match this application: {UNIT_FILE}"
            )

    for path in NGINX_CONFIGS:
        if path.exists():
            content = path.read_text(encoding="utf-8")
            if "Managed by mihomo-sub-generator. Do not edit." not in content:
                raise RuntimeError(
                    f"Refusing to remove an Nginx file without the application marker: {path}"
                )


def _restore_default_site(access_mode: str, previously_disabled: bool | None) -> bool:
    if access_mode != "ip" or previously_disabled is not True or DEFAULT_LINK.exists() or DEFAULT_LINK.is_symlink():
        return False
    if not DEFAULT_TARGET.is_file() or DEFAULT_LINK.parent.is_symlink():
        return False
    DEFAULT_LINK.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_LINK.symlink_to(DEFAULT_TARGET)
    return True


def remove_installation(
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> list[str]:
    """Remove the application and its dedicated TLS/Nginx resources.

    The Nginx package, unrelated virtual hosts, firewall rules and system
    Python packages are deliberately left untouched.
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
    for unit, unit_file, disable_unit in managed_units:
        active = _run([SYSTEMCTL, "is-active", "--quiet", unit], runner=runner)
        if disable_unit:
            enabled = _run([SYSTEMCTL, "is-enabled", "--quiet", unit], runner=runner)
            should_stop = (
                unit_file.exists() or unit_file.is_symlink()
                or active.returncode == 0 or enabled.returncode == 0
            )
            action = "disable"
            command = [SYSTEMCTL, "disable", "--now", unit]
        else:
            should_stop = active.returncode == 0
            action = "stop"
            command = [SYSTEMCTL, "stop", unit]
        if should_stop:
            result = _run(command, runner=runner)
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or f"systemctl {action} failed").strip()
                raise RuntimeError(
                    f"Cannot safely remove while {unit} may still be active: {detail.splitlines()[-1]}"
                )

    # Remove only the two Nginx vhosts owned by this installer.
    for path in NGINX_CONFIGS:
        _remove_path(path)

    restored_default = _restore_default_site(state.access_mode, state.nginx_default_site_disabled)
    if (state.access_mode == "ip" and state.nginx_default_site_disabled is None
            and not DEFAULT_LINK.exists() and not DEFAULT_LINK.is_symlink()):
        warnings.append(
            "Legacy install state does not record whether the stock Nginx default site "
            "was disabled by this installer; it was left unchanged."
        )
    _remove_path(DEPLOY_HOOK)
    _remove_path(RENEW_SERVICE)
    _remove_path(RENEW_TIMER)
    _remove_path(UNIT_FILE)

    daemon_reload = _run([SYSTEMCTL, "daemon-reload"], runner=runner)
    if daemon_reload.returncode != 0:
        detail = (daemon_reload.stderr or daemon_reload.stdout or "systemctl daemon-reload failed").strip()
        warnings.append("Could not reload systemd unit definitions: " + detail.splitlines()[-1])

    # Test the remaining Nginx configuration before asking a running server to reload.
    if Path(NGINX).is_file():
        test = _run([NGINX, "-t"], timeout=30, runner=runner)
        if test.returncode != 0:
            detail = (test.stderr or test.stdout or "nginx -t failed").strip()
            warnings.append(
                "Nginx configuration test failed after removing the managed vhost; "
                "Nginx was not reloaded: " + detail.splitlines()[-1]
            )
        else:
            active = _run([SYSTEMCTL, "is-active", "--quiet", "nginx"], runner=runner)
            if active.returncode == 0:
                reload_result = _run([SYSTEMCTL, "reload", "nginx"], runner=runner)
                if reload_result.returncode != 0:
                    detail = (reload_result.stderr or reload_result.stdout or "").strip()
                    warnings.append(
                        "Could not reload Nginx: "
                        + (detail.splitlines()[-1] if detail else "systemctl reload failed")
                    )

    # These directories are exclusively allocated to this application's Certbot
    # installation; certificates are removed locally, not revoked at Let's Encrypt.
    for path in (LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR, WEBROOT):
        _remove_path(path)

    for path in (INSTALL_DIR, STATE_DIR, CONFIG_DIR):
        _remove_path(path)

    try:
        pwd.getpwnam(APP_NAME)
    except KeyError:
        pass
    else:
        result = _run([USERDEL, APP_NAME], timeout=30, runner=runner)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            warnings.append(
                "Could not remove the application system account"
                + (f": {detail.splitlines()[-1]}" if detail else "")
            )

    try:
        grp.getgrnam(APP_NAME)
    except KeyError:
        pass
    else:
        result = _run([GROUPDEL, APP_NAME], timeout=30, runner=runner)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            warnings.append(
                "Could not remove the application system group"
                + (f": {detail.splitlines()[-1]}" if detail else "")
            )

    print("Mihomo Subscription Generator has been removed.")
    print("Application, database, generated files, configuration and local certificates were deleted.")
    print("Nginx package, unrelated Nginx sites, firewall rules and system packages were preserved.")
    if restored_default:
        print("The stock Nginx default site was re-enabled.")
    if warnings:
        print("Removal completed with warnings:")
        for warning in warnings:
            print(f"  - {warning}")
    return warnings
