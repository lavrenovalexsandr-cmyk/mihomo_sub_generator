"""Read-only preflight for partial-removal resource paths.

This module resolves only installer-owned paths. It does not stop services,
delete files, or change account ownership; execution is a later stage.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .nginx_config import validate_managed_path, MANAGED_MARKER
from .removal_plan import RemovalPlan
from .settings import (
    APP_NAME, CERTBOT_VENV, CONFIG_DIR, DEPLOY_HOOK, ENV_FILE, INSTALL_DIR,
    LE_CONFIG_DIR, LE_LOGS_DIR, LE_WORK_DIR, NGINX_CONFIG_DIR,
    NGINX_MANAGED_CONFIGS, RENEW_SERVICE, RENEW_TIMER, STATE_DIR, STATE_FILE,
    UNIT_FILE, WEBROOT,
)
from .state import InstallState, load_state


@dataclass(frozen=True)
class RemovalPreflight:
    """Validated exact paths for a plan, grouped by logical resource name."""

    state: InstallState
    paths: tuple[tuple[str, tuple[Path, ...]], ...]
    runtime_service_path: Path | None = None

    def paths_for(self, resource: str) -> tuple[Path, ...]:
        for name, paths in self.paths:
            if name == resource:
                return paths
        return ()


def _reject_unsafe_path(path: Path) -> None:
    """Reject symlink roots and mount points before a later recursive delete."""
    if path.is_symlink():
        raise RuntimeError(f"Refusing an installer-managed symlink: {path}")
    if path.exists() and os.path.ismount(path):
        raise RuntimeError(f"Refusing an installer-managed mount point: {path}")


def _validate_state_file() -> InstallState:
    _reject_unsafe_path(CONFIG_DIR)
    if not STATE_FILE.is_file() or STATE_FILE.is_symlink():
        raise RuntimeError(
            f"Installer state was not found or is unsafe at {STATE_FILE}; "
            "refusing an unsafe partial removal"
        )
    return load_state(STATE_FILE)


def _validate_service_unit() -> None:
    if not UNIT_FILE.exists() and not UNIT_FILE.is_symlink():
        return
    _reject_unsafe_path(UNIT_FILE)
    if not UNIT_FILE.is_file():
        raise RuntimeError(f"Systemd unit is not a regular file: {UNIT_FILE}")
    content = UNIT_FILE.read_text(encoding="utf-8")
    if f"WorkingDirectory={INSTALL_DIR}" not in content or f"User={APP_NAME}" not in content:
        raise RuntimeError(f"Existing systemd unit does not match this application: {UNIT_FILE}")


def _nginx_paths(state: InstallState) -> tuple[Path, ...]:
    paths = (
        (Path(state.nginx_config_file),)
        if state.nginx_config_file
        else NGINX_MANAGED_CONFIGS
    )
    for path in paths:
        try:
            validate_managed_path(path, NGINX_CONFIG_DIR)
        except ValueError as exc:
            raise RuntimeError(f"Unsafe recorded Nginx configuration path: {path}") from exc
        if path.exists() or path.is_symlink():
            _reject_unsafe_path(path)
            if not path.is_file():
                raise RuntimeError(f"Managed Nginx config is not a regular file: {path}")
            if MANAGED_MARKER not in path.read_text(encoding="utf-8"):
                raise RuntimeError(
                    f"Refusing to remove an Nginx file without the application marker: {path}"
                )
    return paths


def resolve_removal_preflight(plan: RemovalPlan) -> RemovalPreflight:
    """Validate all selected resource roots and return their exact paths.

    Missing paths are accepted to make retries after an interrupted partial
    removal idempotent. Shared parent directories are never included as
    deletion targets.
    """
    state = _validate_state_file()
    paths: list[tuple[str, tuple[Path, ...]]] = []

    for action in plan.actions:
        resource = action.resource
        resolved: tuple[Path, ...] = ()

        if resource == "application_systemd_unit":
            _validate_service_unit()
            resolved = (UNIT_FILE,)
        elif resource == "managed_nginx_config":
            resolved = _nginx_paths(state)
        elif resource == "application_code":
            resolved = (INSTALL_DIR / "app",)
        elif resource == "application_templates":
            resolved = (INSTALL_DIR / "templates",)
        elif resource == "application_requirements":
            resolved = (INSTALL_DIR / "requirements.txt",)
        elif resource == "application_virtualenv":
            resolved = (INSTALL_DIR / ".venv",)
        elif resource == "sqlite_database":
            resolved = (STATE_DIR / "app.sqlite3",)
        elif resource == "generated_files":
            resolved = (STATE_DIR / "generated",)
        elif resource == "application_env":
            resolved = (ENV_FILE,)
        elif resource == "certbot_virtualenv":
            resolved = (CERTBOT_VENV,)
        elif resource == "letsencrypt_config_and_certificates":
            resolved = (LE_CONFIG_DIR,)
        elif resource == "letsencrypt_work_directory":
            resolved = (LE_WORK_DIR,)
        elif resource == "letsencrypt_logs_directory":
            resolved = (LE_LOGS_DIR,)
        elif resource == "acme_webroot":
            resolved = (WEBROOT,)
        elif resource == "certificate_deploy_hook":
            resolved = (DEPLOY_HOOK,)
        elif resource == "certbot_renewal_service":
            resolved = (RENEW_SERVICE,)
        elif resource == "certbot_renewal_timer":
            resolved = (RENEW_TIMER,)
        elif resource == "installer_state_metadata":
            resolved = (STATE_FILE,)
        elif resource == "application_system_account":
            resolved = ()
        else:
            raise RuntimeError(f"Unknown removal resource in plan: {resource}")

        for path in resolved:
            if path.is_relative_to(INSTALL_DIR):
                _reject_unsafe_path(INSTALL_DIR)
            elif path.is_relative_to(STATE_DIR):
                _reject_unsafe_path(STATE_DIR)
            elif path.is_relative_to(CONFIG_DIR):
                _reject_unsafe_path(CONFIG_DIR)
            _reject_unsafe_path(path)
        paths.append((resource, resolved))

    # Removing a live database, generated output, or app.env while the service
    # is running is unsafe. Validate the unit even when the user chose to keep
    # it; the executor will stop it temporarily and decide whether to restart.
    selected_resources = {action.resource for action in plan.actions}
    needs_temporary_stop = bool(
        selected_resources
        & {"sqlite_database", "generated_files", "application_env"}
    ) and "application_systemd_unit" not in selected_resources
    runtime_service_path = None
    if needs_temporary_stop:
        _validate_service_unit()
        runtime_service_path = UNIT_FILE

    return RemovalPreflight(
        state=state,
        paths=tuple(paths),
        runtime_service_path=runtime_service_path,
    )
