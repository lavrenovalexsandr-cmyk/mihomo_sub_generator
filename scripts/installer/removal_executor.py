"""Executor for the application-only portion of partial removal.

Infrastructure (Nginx/Certbot), account deletion and installer metadata are
intentionally handled by later stages. This executor accepts only a fully
validated plan and stops at the first critical failure.
"""
from __future__ import annotations

import subprocess
from typing import Callable

from .removal_ops import reload_systemd, remove_path, stop_and_disable_units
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


def execute_application_removal(
    validated: ValidatedRemoval,
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> RemovalReport:
    """Execute selected application resources after read-only validation.

    The entire plan is checked for supported resources before the first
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
            preserved_resources=tuple(
                component.value for component in sorted(plan.preserved, key=lambda item: item.value)
            ),
            errors=(
                "This executor does not yet support: " + ", ".join(unsupported),
            ),
        )

    removed: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []
    unit_file_removed = False

    for action in plan.actions:
        resource = action.resource
        paths = validated.preflight.paths_for(resource)
        if not paths:
            errors.append(f"{resource}: validated path is missing from preflight")
            break

        try:
            if resource == "application_systemd_unit":
                stop_and_disable_units(
                    [(f"{APP_NAME}.service", paths[0], True)],
                    runner=runner,
                    systemctl=SYSTEMCTL,
                )

            for path in paths:
                # The filesystem may have changed since preflight. A selected
                # resource root that became a symlink is no longer the path
                # that was approved and must not be silently unlinked.
                if path.is_symlink():
                    raise RuntimeError(
                        f"Validated resource changed into a symlink: {path}"
                    )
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
        preserved_resources=tuple(
            component.value for component in sorted(plan.preserved, key=lambda item: item.value)
        ),
        warnings=tuple(warnings),
        errors=tuple(errors),
    )
