"""Reusable low-level operations for removing installer-managed resources."""
from __future__ import annotations

import grp
import os
import pwd
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Callable, Iterable


CommandRunner = Callable[..., subprocess.CompletedProcess]


def _assert_no_mount_points(path: Path) -> None:
    """Inspect a tree without following symlinks and reject every mount point.

    The complete scan happens before deletion, so discovering a nested mount
    cannot leave the surrounding tree half-removed.
    """
    pending = [path]
    while pending:
        current = pending.pop()
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RuntimeError(f"Cannot safely inspect removal path {current}: {exc}") from exc

        if stat.S_ISLNK(info.st_mode):
            continue
        if os.path.ismount(current):
            raise RuntimeError(f"Refusing to recursively remove a mount point: {current}")
        if not stat.S_ISDIR(info.st_mode):
            continue

        try:
            with os.scandir(current) as entries:
                children = [Path(entry.path) for entry in entries]
        except OSError as exc:
            raise RuntimeError(f"Cannot safely inspect directory {current}: {exc}") from exc
        pending.extend(children)


def validate_removal_path(path: Path) -> None:
    """Recheck a preflight-approved resource immediately before execution."""
    path = Path(path)
    if path.is_symlink():
        raise RuntimeError(f"Validated resource changed into a symlink: {path}")
    if path.exists():
        _assert_no_mount_points(path)


def remove_path(path: Path) -> None:
    """Remove only the named path; never follow symlinks or cross mount points."""
    path = Path(path)
    if path.is_symlink():
        path.unlink()
        return
    if not path.exists():
        return

    _assert_no_mount_points(path)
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
    Known inactive/not-found statuses are accepted. Unexpected query failures
    abort removal rather than being mistaken for an inactive service.
    """
    for unit, unit_file, disable_unit in units:
        active = run_command(
            [systemctl, "is-active", "--quiet", unit], runner=runner
        )
        if active.returncode not in {0, 3, 4}:
            detail = (active.stderr or active.stdout or "systemctl is-active failed").strip()
            raise RuntimeError(
                f"Cannot determine whether {unit} is active: "
                f"{detail.splitlines()[-1]}"
            )

        enabled = None
        if disable_unit:
            enabled = run_command(
                [systemctl, "is-enabled", "--quiet", unit], runner=runner
            )
            if enabled.returncode not in {0, 1, 4}:
                detail = (enabled.stderr or enabled.stdout or "systemctl is-enabled failed").strip()
                raise RuntimeError(
                    f"Cannot determine whether {unit} is enabled: "
                    f"{detail.splitlines()[-1]}"
                )

        should_stop = (
            unit_file.exists()
            or unit_file.is_symlink()
            or active.returncode == 0
            or (enabled is not None and enabled.returncode == 0)
        )
        if not should_stop:
            continue

        action = "disable" if disable_unit else "stop"
        command = (
            [systemctl, "disable", "--now", unit]
            if disable_unit
            else [systemctl, "stop", unit]
        )
        result = run_command(command, runner=runner)
        if result.returncode != 0:
            detail = (
                result.stderr or result.stdout or f"systemctl {action} failed"
            ).strip()
            raise RuntimeError(
                f"Cannot safely remove while {unit} may still be active: "
                f"{detail.splitlines()[-1]}"
            )


def stop_unit_temporarily(
    unit: str,
    *,
    runner: CommandRunner = subprocess.run,
    systemctl: str,
) -> bool:
    """Stop a running unit for a data/config operation; return prior active state."""
    active = run_command(
        [systemctl, "is-active", "--quiet", unit], runner=runner
    )
    if active.returncode not in {0, 3, 4}:
        detail = (active.stderr or active.stdout or "systemctl is-active failed").strip()
        raise RuntimeError(
            f"Cannot determine whether {unit} is active: {detail.splitlines()[-1]}"
        )
    if active.returncode != 0:
        return False

    result = run_command([systemctl, "stop", unit], runner=runner)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "systemctl stop failed").strip()
        raise RuntimeError(
            f"Cannot safely modify application data while {unit} may be active: "
            f"{detail.splitlines()[-1]}"
        )
    return True


def start_unit(
    unit: str,
    *,
    runner: CommandRunner = subprocess.run,
    systemctl: str,
) -> None:
    """Restart a unit that was active before a temporary removal operation."""
    result = run_command([systemctl, "start", unit], runner=runner)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "systemctl start failed").strip()
        raise RuntimeError(f"Could not restart {unit}: {detail.splitlines()[-1]}")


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



def remove_system_account_strict(
    app_name: str,
    *,
    userdel: str,
    groupdel: str,
    runner: CommandRunner = subprocess.run,
) -> None:
    """Remove the dedicated app user/group or fail without hiding partial errors.

    The group is checked after userdel because userdel may already remove the
    private user group. A failed userdel aborts before group deletion.
    """
    try:
        pwd.getpwnam(app_name)
    except KeyError:
        pass
    else:
        result = run_command([userdel, app_name], timeout=30, runner=runner)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "userdel failed").strip()
            raise RuntimeError(
                "Could not remove the application system account: "
                + detail.splitlines()[-1]
            )

    try:
        grp.getgrnam(app_name)
    except KeyError:
        return

    result = run_command([groupdel, app_name], timeout=30, runner=runner)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "groupdel failed").strip()
        raise RuntimeError(
            "Could not remove the application system group: "
            + detail.splitlines()[-1]
        )
