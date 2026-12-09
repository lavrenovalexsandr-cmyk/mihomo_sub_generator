"""Read-only validation and preview for partial-removal plans.

This module connects the pure planner with filesystem preflight and the optional
system-account ownership check. It performs no system or filesystem mutations.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .removal_ownership import AccountOwnershipCheck, check_account_ownership
from .removal_plan import (
    RemovalPlan,
    RemovalSelection,
    build_removal_plan,
)
from .removal_preflight import RemovalPreflight, resolve_removal_preflight


@dataclass(frozen=True)
class ValidatedRemoval:
    """A plan that passed all applicable read-only safety checks."""

    plan: RemovalPlan
    preflight: RemovalPreflight
    account_ownership: AccountOwnershipCheck | None = None


def validate_removal_selection(
    selection: RemovalSelection,
    *,
    preflight_resolver: Callable[[RemovalPlan], RemovalPreflight] | None = None,
    ownership_checker: Callable[[RemovalPreflight], AccountOwnershipCheck] | None = None,
) -> ValidatedRemoval:
    """Build and validate a removal plan without performing any mutations.

    The order is intentional: normalize/build the plan, validate exact selected
    paths, and only then inspect account ownership when account removal was
    explicitly requested. A failed check raises before an executor can run.
    """
    plan = build_removal_plan(selection)
    resolve = preflight_resolver or resolve_removal_preflight
    check_ownership = ownership_checker or check_account_ownership

    preflight = resolve(plan)
    account_check = (
        check_ownership(preflight)
        if plan.requires_account_ownership_check
        else None
    )
    return ValidatedRemoval(
        plan=plan,
        preflight=preflight,
        account_ownership=account_check,
    )


_COMPONENT_LABELS = {
    "application_files": "Application files",
    "application_service": "Application systemd service",
    "application_data": "Application data (SQLite and generated files)",
    "application_config": "Application configuration and secrets",
    "nginx_config": "Managed Nginx configuration",
    "lets_encrypt": "Let's Encrypt / Certbot infrastructure and local certificates",
    "system_account": "Application system user and group",
}


def format_removal_preview(validated: ValidatedRemoval) -> str:
    """Render a deterministic human-readable preview of a validated plan."""
    plan = validated.plan
    lines = ["Removal plan:", ""]

    for component in sorted(plan.effective, key=lambda item: item.value):
        label = _COMPONENT_LABELS[component.value]
        suffix = " (added automatically)" if component in plan.automatically_added else ""
        lines.append(f"  REMOVE: {label}{suffix}")

    if plan.preserves_install_metadata:
        lines.extend(("", "  PRESERVE: Installer metadata (install.json)"))

    if plan.preserved:
        lines.extend(("", "Preserved components:"))
        for component in sorted(plan.preserved, key=lambda item: item.value):
            lines.append(f"  KEEP: {_COMPONENT_LABELS[component.value]}")

    if plan.remove_install_metadata:
        lines.extend(("", "  REMOVE LAST: Installer metadata (install.json)"))

    if any(component.value == "nginx_config" for component in plan.effective):
        lines.extend((
            "",
            "  NGINX: only the managed application config is removed",
            "  NGINX: remaining configuration is tested; active Nginx is reloaded",
        ))

    if any(component.value == "lets_encrypt" for component in plan.effective):
        lines.extend((
            "",
            "  CERTBOT: renewal timer is disabled and renewal service stopped first",
            "  CERTIFICATES: local files are deleted; certificates are not revoked",
        ))

    runtime_dependent = any(
        component.value == "application_data"
        for component in plan.effective
    )
    service_removed = any(
        component.value == "application_service" for component in plan.effective
    )
    if runtime_dependent and not service_removed:
        lines.extend((
            "",
            "  SERVICE: temporarily stopped while application data is removed",
            "  SERVICE: restarted afterward if it was active",
        ))

    if validated.account_ownership is not None:
        check = validated.account_ownership
        lines.extend(("", "System-account ownership check: PASSED"))
        if check.uid is not None:
            lines.append(f"  UID: {check.uid}")
        if check.gid is not None:
            lines.append(f"  GID: {check.gid}")
        if check.empty_parent_directories:
            lines.append("  Shared directories expected to become empty:")
            lines.extend(f"    - {path}" for path in check.empty_parent_directories)
        lines.append("  The application user is removed before the private group.")
        lines.append("  Installer metadata is removed only after account removal succeeds.")

    lines.extend(("", "No changes have been made to the system."))
    return "\n".join(lines)
