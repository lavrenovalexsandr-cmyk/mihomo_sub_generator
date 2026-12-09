"""Reusable low-level operations for removing installer-managed resources."""
from __future__ import annotations

import grp
import os
import pwd
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Iterable


CommandRunner = Callable[..., subprocess.CompletedProcess]


def remove_path(path: Path) -> None:
    """Remove only the named path; never follow symlinks or cross mount points."""
    path = Path(path)
    if path.is_symlink():
        path.unlink()
    elif path.exists():
        if os.path.ismount(path):
            raise RuntimeError(f"Refusing to recursively remove a mount point: {path}")
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


def run_command(
    command: list[str],
    *,
    timeout: int = 60,
    runner: CommandRunner = subprocess.run,
) -> subprocess.CompletedProcess:
    """Run a system command without raising on a non-zero exit status."""
    return runner(
        command, check=False, capture_output=True, text=True, timeout=timeout
    )


def stop_and_disable_units(
    units: Iterable[tuple[str, Path, bool]],
    *,
    runner: CommandRunner = subprocess.run,
    systemctl: str,
) -> None:
    """Stop managed units before their unit files are removed.

    Each tuple contains (unit name, unit-file path, disable-before-stop).
    Missing and already inactive units are treated as normal.
    """
    for unit, unit_file, disable_unit in units:
        active = run_command(
            [systemctl, "is-active", "--quiet", unit], runner=runner
        )
        if disable_unit:
            enabled = run_command(
                [systemctl, "is-enabled", "--quiet", unit], runner=runner
            )
            should_stop = (
                unit_file.exists()
                or unit_file.is_symlink()
                or active.returncode == 0
                or enabled.returncode == 0
            )
            action = "disable"
            command = [systemctl, "disable", "--now", unit]
        else:
            should_stop = active.returncode == 0
            action = "stop"
            command = [systemctl, "stop", unit]

        if should_stop:
            result = run_command(command, runner=runner)
            if result.returncode != 0:
                detail = (
                    result.stderr
                    or result.stdout
                    or f"systemctl {action} failed"
                ).strip()
                raise RuntimeError(
                    f"Cannot safely remove while {unit} may still be active: "
                    f"{detail.splitlines()[-1]}"
                )


def reload_systemd(
    *,
    runner: CommandRunner = subprocess.run,
    systemctl: str,
) -> str | None:
    """Reload systemd definitions and return a warning message on failure."""
    result = run_command([systemctl, "daemon-reload"], runner=runner)
    if result.returncode == 0:
        return None
    detail = (
        result.stderr or result.stdout or "systemctl daemon-reload failed"
    ).strip()
    return "Could not reload systemd unit definitions: " + detail.splitlines()[-1]


def remove_system_account(
    app_name: str,
    *,
    userdel: str,
    groupdel: str,
    runner: CommandRunner = subprocess.run,
) -> list[str]:
    """Remove the application's user and group, reporting non-fatal failures."""
    warnings: list[str] = []
    try:
        pwd.getpwnam(app_name)
    except KeyError:
        pass
    else:
        result = run_command(
            [userdel, app_name], timeout=30, runner=runner
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            warnings.append(
                "Could not remove the application system account"
                + (f": {detail.splitlines()[-1]}" if detail else "")
            )

    try:
        grp.getgrnam(app_name)
    except KeyError:
        pass
    else:
        result = run_command(
            [groupdel, app_name], timeout=30, runner=runner
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            warnings.append(
                "Could not remove the application system group"
                + (f": {detail.splitlines()[-1]}" if detail else "")
            )
    return warnings
