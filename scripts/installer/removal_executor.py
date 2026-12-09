"""Executor for the application-only portion of partial removal.

Infrastructure (Nginx/Certbot), account deletion and installer metadata are
intentionally handled by later stages. This executor accepts only a fully
validated plan and stops at the first critical failure.
"""
from __future__ import annotations

import subprocess
from typing import Callable

from .removal_ops import (
    reload_systemd,
    remove_path,
    stop_and_disable_units,
    validate_removal_path,
)
from .removal_plan import RemovalReport
from .removal_validation import ValidatedRemoval
from .settings import APP_NAME, SYSTEMCTL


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
    """Execute selected application resources after read-only validation.

    The entire plan and every selected path are checked again before the first
    mutation. Each resource is then removed in planner order. A critical error
    stops subsequent work and is returned alongside the completed actions.
    """
    plan = validated.plan
    unsupported = [
        action.resource
        for action in plan.actions
        if action.resource not in _APPLICATION_RESOURCES
    ]
    if unsupported:
        return RemovalReport(
            preserved_resources=_preserved_components(validated),
            errors=(
                "This executor does not yet support: " + ", ".join(unsupported),
            ),
        )

    # Do not stop a service or remove an earlier resource if a later selected
    # path is missing from the validated map, became a symlink, or contains a
    # nested mount point since preflight.
    resolved_paths: dict[str, tuple] = {}
    try:
        for action in plan.actions:
            paths = validated.preflight.paths_for(action.resource)
            if not paths:
                raise RuntimeError(
                    f"{action.resource}: validated path is missing from preflight"
                )
            for path in paths:
                validate_removal_path(path)
            resolved_paths[action.resource] = paths
    except Exception as exc:
        return RemovalReport(
            preserved_resources=_preserved_components(validated),
            errors=(str(exc),),
        )

    removed: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []
    unit_file_removed = False

    for action in plan.actions:
        resource = action.resource
        paths = resolved_paths[resource]

        try:
            if resource == "application_systemd_unit":
                stop_and_disable_units(
                    [(f"{APP_NAME}.service", paths[0], True)],
                    runner=runner,
                    systemctl=SYSTEMCTL,
                )

            for path in paths:
                # Close the small gap between the all-path precheck and this
                # individual operation. remove_path also rescans mount points.
                validate_removal_path(path)
                remove_path(path)

            removed.append(resource)
            if resource == "application_systemd_unit":
                unit_file_removed = True
        except Exception as exc:
            errors.append(f"{resource}: {exc}")
            break

    if unit_file_removed:
        warning_message = reload_systemd(runner=runner, systemctl=SYSTEMCTL)
        if warning_message:
            warnings.append(warning_message)

    return RemovalReport(
        removed_resources=tuple(removed),
        preserved_resources=_preserved_components(validated),
        warnings=tuple(warnings),
        errors=tuple(errors),
    )
