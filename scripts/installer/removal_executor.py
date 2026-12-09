"""Executor for validated Partial Remove plans.

Only installer-owned resources named by the validated plan are touched.
Infrastructure removal is deliberately ordered: renewal units are stopped
before their files/certificates, and Nginx validates/reloads after its managed
vhost is removed. The executor stops at the first critical failure.
"""
from __future__ import annotations

import subprocess
from typing import Callable

from .nginx_config import NginxConfigManager
from .removal_ops import (
    reload_systemd,
    remove_path,
    remove_system_account_strict,
    start_unit,
    stop_and_disable_units,
    stop_unit_temporarily,
    validate_removal_path,
)
from .removal_plan import RemovalReport
from .removal_validation import ValidatedRemoval
from .settings import (
    APP_NAME,
    NGINX,
    NGINX_CONFIG_DIR,
    RENEW_SERVICE,
    RENEW_TIMER,
    SYSTEMCTL,
    USERDEL,
    GROUPDEL,
    INSTALL_DIR,
    STATE_DIR,
    CONFIG_DIR,
)


_APPLICATION_RESOURCES = frozenset({
    "application_systemd_unit",
    "application_code",
    "application_templates",
    "application_requirements",
    "application_virtualenv",
    "sqlite_database",
    "generated_files",
    "application_env",
})
_INFRASTRUCTURE_RESOURCES = frozenset({
    "managed_nginx_config",
    "certbot_virtualenv",
    "letsencrypt_config_and_certificates",
    "letsencrypt_work_directory",
    "letsencrypt_logs_directory",
    "acme_webroot",
    "certificate_deploy_hook",
    "certbot_renewal_service",
    "certbot_renewal_timer",
})
_SUPPORTED_RESOURCES = _APPLICATION_RESOURCES | _INFRASTRUCTURE_RESOURCES | frozenset({
    "application_system_account",
    "installer_state_metadata",
})
_RUNTIME_DEPENDENT_RESOURCES = frozenset({
    "sqlite_database",
    "generated_files",
    "application_env",
})


def _preserved_components(validated: ValidatedRemoval) -> tuple[str, ...]:
    return tuple(
        component.value
        for component in sorted(validated.plan.preserved, key=lambda item: item.value)
    )


def execute_application_removal(
    validated: ValidatedRemoval,
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> RemovalReport:
    """Execute a validated Partial Remove plan.

    Every selected path is checked again before the first mutation. Data/config
    changes temporarily stop an otherwise preserved application service; it
    is restarted if it was active and app.env was retained.
    """
    plan = validated.plan
    unsupported = [
        action.resource
        for action in plan.actions
        if action.resource not in _SUPPORTED_RESOURCES
    ]
    if unsupported:
        return RemovalReport(
            preserved_resources=_preserved_components(validated),
            errors=("This executor does not yet support: " + ", ".join(unsupported),),
        )

    resources = {action.resource for action in plan.actions}
    needs_temporary_stop = bool(resources & _RUNTIME_DEPENDENT_RESOURCES) and (
        "application_systemd_unit" not in resources
    )

    # Validate the complete selected path set before stopping any service.
    resolved_paths: dict[str, tuple] = {}
    try:
        for action in plan.actions:
            paths = validated.preflight.paths_for(action.resource)
            if not paths and action.resource != "application_system_account":
                raise RuntimeError(
                    f"{action.resource}: validated path is missing from preflight"
                )
            for path in paths:
                validate_removal_path(path)
            resolved_paths[action.resource] = paths

        runtime_path = None
        if needs_temporary_stop:
            runtime_path = validated.preflight.runtime_service_path
            if runtime_path is None:
                raise RuntimeError(
                    "Application service path is missing from the data/config preflight"
                )
            validate_removal_path(runtime_path)
    except Exception as exc:
        return RemovalReport(
            preserved_resources=_preserved_components(validated),
            errors=(str(exc),),
        )

    removed: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []
    systemd_changed = False
    service_was_active = False
    renewal_units_stopped = False

    # Account deletion must never be reached after infrastructure changes have
    # already started. The ownership check is a mandatory read-only precondition.
    if "application_system_account" in resources and validated.account_ownership is None:
        return RemovalReport(
            preserved_resources=_preserved_components(validated),
            errors=(
                "application_system_account: no successful account ownership check",
            ),
        )

    # Stop the application first when it must remain installed during data work.
    if needs_temporary_stop:
        try:
            service_was_active = stop_unit_temporarily(
                f"{APP_NAME}.service", runner=runner, systemctl=SYSTEMCTL
            )
        except Exception as exc:
            return RemovalReport(
                preserved_resources=_preserved_components(validated),
                errors=(f"application_service_stop: {exc}",),
            )

    # A selected Certbot removal must stop and disable renewal before removing
    # either its unit files or the certificate material they may use.
    if "certbot_renewal_timer" in resources or "certbot_renewal_service" in resources:
        try:
            stop_and_disable_units(
                [
                    (RENEW_TIMER.name, resolved_paths["certbot_renewal_timer"][0], True),
                    (RENEW_SERVICE.name, resolved_paths["certbot_renewal_service"][0], False),
                ],
                runner=runner,
                systemctl=SYSTEMCTL,
            )
            renewal_units_stopped = True
        except Exception as exc:
            if service_was_active:
                try:
                    start_unit(
                        f"{APP_NAME}.service", runner=runner, systemctl=SYSTEMCTL
                    )
                except Exception as restart_exc:
                    errors.append(f"application_service_restart: {restart_exc}")
            errors.append(f"certbot_renewal_stop: {exc}")
            warnings.append(
                "Certbot renewal unit state may have changed before the stop "
                "operation failed; inspect the timer and service before retrying."
            )
            return RemovalReport(
                preserved_resources=_preserved_components(validated),
                warnings=tuple(warnings),
                errors=tuple(errors),
            )

    nginx_manager = NginxConfigManager(
        nginx=NGINX,
        systemctl=SYSTEMCTL,
        config_dir=NGINX_CONFIG_DIR,
        runner=runner,
    )

    for action in plan.actions:
        resource = action.resource
        paths = resolved_paths[resource]

        try:
            if resource == "application_system_account":
                if validated.account_ownership is None:
                    raise RuntimeError(
                        "System-account removal has no successful ownership check"
                    )
                remove_system_account_strict(
                    APP_NAME,
                    userdel=USERDEL,
                    groupdel=GROUPDEL,
                    runner=runner,
                )

            elif resource == "installer_state_metadata":
                # This is deliberately the final plan action. Until every
                # managed resource and the optional account are removed, the
                # install state remains available for safe retries.
                for path in paths:
                    validate_removal_path(path)
                    remove_path(path)

            elif resource == "application_systemd_unit":
                stop_and_disable_units(
                    [(f"{APP_NAME}.service", paths[0], True)],
                    runner=runner,
                    systemctl=SYSTEMCTL,
                )
                systemd_changed = True
                for path in paths:
                    validate_removal_path(path)
                    remove_path(path)

            elif resource == "managed_nginx_config":
                # NginxConfigManager checks the ownership marker, tests the
                # remaining configuration and reloads Nginx with rollback.
                for path in paths:
                    validate_removal_path(path)
                    nginx_manager.remove(path)

            elif resource in _INFRASTRUCTURE_RESOURCES:
                for path in paths:
                    validate_removal_path(path)
                    remove_path(path)
                if resource in {"certbot_renewal_service", "certbot_renewal_timer"}:
                    systemd_changed = True

            else:
                for path in paths:
                    validate_removal_path(path)
                    remove_path(path)

            removed.append(resource)
        except Exception as exc:
            errors.append(f"{resource}: {exc}")
            break

    if systemd_changed:
        warning_message = reload_systemd(runner=runner, systemctl=SYSTEMCTL)
        if warning_message:
            warnings.append(warning_message)

    if service_was_active:
        if "application_env" in removed:
            warnings.append(
                "Application service was left stopped because app.env was removed."
            )
        elif "application_systemd_unit" in removed:
            # The service was explicitly removed and must remain stopped.
            pass
        else:
            try:
                start_unit(
                    f"{APP_NAME}.service", runner=runner, systemctl=SYSTEMCTL
                )
            except Exception as exc:
                errors.append(f"application_service_restart: {exc}")

    if renewal_units_stopped and errors:
        warnings.append(
            "Certbot renewal units were stopped before removal failed; "
            "review their state before retrying."
        )

    if "installer_state_metadata" in removed:
        # Never recursively remove shared roots. Remove only directories that
        # are genuinely empty; unexpected administrator files are preserved.
        for directory in (INSTALL_DIR, STATE_DIR, CONFIG_DIR):
            try:
                validate_removal_path(directory)
                directory.rmdir()
            except FileNotFoundError:
                pass
            except OSError as exc:
                if directory.exists() or directory.is_symlink():
                    warnings.append(
                        f"Preserved non-empty or inaccessible managed directory "
                        f"{directory}: {exc}"
                    )
            except Exception as exc:
                errors.append(f"managed_directory_cleanup ({directory}): {exc}")
                break

    return RemovalReport(
        removed_resources=tuple(removed),
        preserved_resources=_preserved_components(validated),
        warnings=tuple(warnings),
        errors=tuple(errors),
    )
