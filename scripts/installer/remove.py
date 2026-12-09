"""Complete removal of a Mihomo Subscription Generator installation.

Full Remove is intentionally a thin policy wrapper around the same planner,
read-only validation and executor used by Partial Remove. This keeps resource
ordering, path safety and retry behavior consistent between both workflows.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable

from .console import success, warning
from .removal_ops import remove_path as _remove_path
from .removal_plan import RemovalComponent, RemovalSelection
from .removal_validation import validate_removal_selection
from .removal_executor import execute_application_removal


def remove_installation(
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> list[str]:
    """Remove every managed component after read-only validation.

    Nginx itself, unrelated virtual hosts, firewall rules and system packages
    are preserved. User data and local certificates are included because this
    is the explicitly confirmed Full Remove operation.
    """
    selection = RemovalSelection(frozenset(RemovalComponent))
    validated = validate_removal_selection(selection)
    report = execute_application_removal(validated, runner=runner)

    if report.errors:
        raise RuntimeError("; ".join(report.errors))

    success("Mihomo Subscription Generator has been removed.")
    print(
        "Application code, database, generated files, configuration, local "
        "certificates and managed Nginx configuration were removed."
    )
    print(
        "Nginx package and service, unrelated Nginx configuration, firewall "
        "rules and system packages were preserved."
    )
    if report.warnings:
        warning("Removal completed with warnings:")
        for message in report.warnings:
            warning(f"  - {message}")
    return list(report.warnings)
