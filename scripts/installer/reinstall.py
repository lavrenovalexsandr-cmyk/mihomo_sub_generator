"""Safe Partial Reinstall that refreshes application code while preserving data.

The operation deliberately does not touch app.env, SQLite/generated data,
installer state, account ownership, Certbot/Let's Encrypt resources or Nginx.
"""
from __future__ import annotations

import grp
import os
import pwd
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import deployment
from .removal_ops import (
    reload_systemd,
    run_command,
    start_unit,
    stop_unit_temporarily,
    validate_removal_path,
)
from .settings import (
    CONFIG_DIR,
    ENV_FILE,
    INSTALL_DIR,
    SERVICE_GROUP,
    SERVICE_NAME,
    SERVICE_USER,
    STATE_DIR,
    STATE_FILE,
    SYSTEMCTL,
    UNIT_FILE,
)
from .state import InstallState, load_state


@dataclass(frozen=True)
class ReinstallPreflight:
    """Read-only facts required to perform a preserving reinstall."""

    source_dir: Path
    state: InstallState
    uid: int
    gid: int
    unit_exists: bool


@dataclass(frozen=True)
class ReinstallResult:
    """Outcome of a successful reinstall."""

    preserved: tuple[str, ...]
    warnings: tuple[str, ...] = ()


def _require_regular_file(path: Path, label: str) -> None:
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"{label} is missing, not a regular file, or is a symlink: {path}")


def _require_directory(path: Path, label: str) -> None:
    if path.is_symlink() or not path.is_dir():
        raise RuntimeError(f"{label} is missing, not a directory, or is a symlink: {path}")


def resolve_reinstall_preflight(
    source_dir: Path,
    *,
    state_loader: Callable[[Path], InstallState] = load_state,
    user_lookup=None,
    group_lookup=None,
) -> ReinstallPreflight:
    """Validate all required existing state without changing the host."""
    source = Path(source_dir).resolve()
    for path, label in (
        (source / "app" / "main.py", "Source application"),
        (source / "requirements.txt", "Source requirements"),
        (source / "templates" / "by_Lavrenov.yaml", "Source template"),
    ):
        _require_regular_file(path, label)

    _require_directory(INSTALL_DIR, "Application installation directory")
    _require_directory(STATE_DIR, "Application data directory")
    _require_directory(CONFIG_DIR, "Application configuration directory")
    _require_directory(UNIT_FILE.parent, "systemd unit directory")
    _require_regular_file(STATE_FILE, "Installer state")
    _require_regular_file(ENV_FILE, "Application configuration")

    state = state_loader(STATE_FILE)
    state.validate()

    for path, label in (
        (STATE_DIR / "app.sqlite3", "SQLite database"),
        (STATE_DIR / "generated", "Generated files directory"),
    ):
        if path.exists() or path.is_symlink():
            if path.is_symlink():
                raise RuntimeError(f"Refusing to reinstall with a symlinked preserved resource: {path}")
            if label.endswith("directory") and not path.is_dir():
                raise RuntimeError(f"Preserved resource is not a directory: {path}")
            if label == "SQLite database" and not path.is_file():
                raise RuntimeError(f"Preserved resource is not a regular file: {path}")

    for path in (
        INSTALL_DIR / "app",
        INSTALL_DIR / "templates",
        INSTALL_DIR / "requirements.txt",
        INSTALL_DIR / ".venv",
        UNIT_FILE,
    ):
        if path.exists() or path.is_symlink():
            validate_removal_path(path)
            if path.is_dir() and path.is_symlink():
                raise RuntimeError(f"Refusing to replace symlink: {path}")

    unit_exists = UNIT_FILE.exists()
    if unit_exists:
        _require_regular_file(UNIT_FILE, "Application systemd unit")
        unit_text = UNIT_FILE.read_text(encoding="utf-8")
        required_lines = (
            f"User={SERVICE_USER}",
            f"Group={SERVICE_GROUP}",
            f"WorkingDirectory={INSTALL_DIR}",
            f"EnvironmentFile={ENV_FILE}",
        )
        if any(line not in unit_text for line in required_lines):
            raise RuntimeError(
                "Existing systemd unit does not match this installation; refusing to overwrite it"
            )

    get_user = user_lookup or pwd.getpwnam
    get_group = group_lookup or grp.getgrnam
    try:
        account = get_user(SERVICE_USER)
        group = get_group(SERVICE_GROUP)
    except KeyError as exc:
        raise RuntimeError(
            "Application system account/group is missing; Partial Reinstall cannot recreate it safely"
        ) from exc
    if account.pw_gid != group.gr_gid:
        raise RuntimeError("Application user does not use its dedicated private group")

    return ReinstallPreflight(
        source_dir=source,
        state=state,
        uid=account.pw_uid,
        gid=group.gr_gid,
        unit_exists=unit_exists,
    )


def execute_partial_reinstall(
    validated: ReinstallPreflight,
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    env_builder=None,
    health_waiter: Callable[[int, Callable[[str], None]], None] | None = None,
    start_service: Callable[..., None] | None = None,
    logger: Callable[[str], None] = print,
) -> ReinstallResult:
    """Replace application code/venv/unit with rollback while preserving data."""
    log = logger
    enabled_result = run_command(
        [SYSTEMCTL, "is-enabled", "--quiet", f"{SERVICE_NAME}.service"],
        runner=runner,
    )
    if enabled_result.returncode not in {0, 1, 4}:
        detail = (enabled_result.stderr or enabled_result.stdout or "systemctl is-enabled failed").strip()
        raise RuntimeError(f"Cannot determine the application service enablement state: {detail}")
    enabled_before = enabled_result.returncode == 0
    active_before = stop_unit_temporarily(
        f"{SERVICE_NAME}.service", runner=runner, systemctl=SYSTEMCTL
    )

    stage_dir = Path(tempfile.mkdtemp(prefix=".reinstall-", dir=INSTALL_DIR))
    backup_dir = stage_dir / "backup"
    backup_dir.mkdir()
    staged_code = stage_dir / "new"
    staged_code.mkdir()
    targets = ("app", "templates", "requirements.txt", ".venv")
    backed_up: list[str] = []
    installed: list[str] = []
    unit_backed_up = False
    unit_written = False

    def _remove_target(name: str) -> None:
        target = INSTALL_DIR / name
        if target.exists() or target.is_symlink():
            validate_removal_path(target)
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink()

    try:
        log("Stage 1/5: stage fresh application source and templates")
        deployment.copy_application(validated.source_dir, staged_code)

        log("Stage 2/5: preserve current code and virtualenv for rollback")
        for name in targets:
            target = INSTALL_DIR / name
            if target.exists() or target.is_symlink():
                validate_removal_path(target)
                os.replace(target, backup_dir / name)
                backed_up.append(name)

        if UNIT_FILE.exists():
            os.replace(UNIT_FILE, backup_dir / "service.unit")
            unit_backed_up = True

        log("Stage 3/5: install refreshed application code and dependencies")
        for name in ("app", "templates", "requirements.txt"):
            os.replace(staged_code / name, INSTALL_DIR / name)
            installed.append(name)

        # Register before creation: a failed pip/venv operation may leave a
        # partially-created directory that must be removed before rollback.
        installed.append(".venv")

        def checked_runner(command, **kwargs):
            timeout = kwargs.get("timeout", 300)
            result = runner(
                command, check=False, capture_output=False, text=True, timeout=timeout
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"Command failed with exit status {result.returncode}: {' '.join(command)}"
                )
            return result

        deployment.create_virtual_environment(
            INSTALL_DIR, checked_runner, env_builder=env_builder,
        )

        from .core import render_service  # deferred to avoid the core/reinstall import cycle
        deployment.write_new_file(
            UNIT_FILE,
            render_service(validated.state.internal_port),
            0o644,
            0,
            0,
        )
        unit_written = True

        log("Stage 4/5: reload systemd, start service and verify health")
        reload_warning = reload_systemd(runner=runner, systemctl=SYSTEMCTL)
        if reload_warning:
            raise RuntimeError(reload_warning)
        starter = start_service or deployment.start_service
        starter(SYSTEMCTL, SERVICE_NAME, checked_runner, log)
        waiter = health_waiter or deployment.wait_for_health
        waiter(validated.state.internal_port, log)

        log("Stage 5/5: remove rollback copies")
        cleanup_warnings = ()
        try:
            shutil.rmtree(stage_dir)
        except OSError as cleanup_exc:
            cleanup_warnings = (
                f"Reinstall succeeded, but rollback copies remain at {stage_dir}: {cleanup_exc}",
            )
        return ReinstallResult(
            preserved=(
                "SQLite database",
                "generated files",
                "app.env secrets and administrator credentials",
                "installer state and current access URL",
                "application system account/group",
                "Certbot and local Let's Encrypt certificates",
                "managed and unrelated Nginx configuration",
                "firewall rules and system packages",
            ),
            warnings=cleanup_warnings,
        )
    except Exception as exc:
        log("Reinstall failed; restoring the previous application files")
        rollback_errors: list[str] = []
        try:
            result = runner(
                [SYSTEMCTL, "stop", f"{SERVICE_NAME}.service"],
                check=False, capture_output=True, text=True, timeout=60,
            )
            if result.returncode != 0:
                rollback_errors.append("could not stop the partially installed service")
        except Exception as rollback_exc:
            rollback_errors.append(f"could not stop the partially installed service: {rollback_exc}")

        for name in reversed(installed):
            try:
                _remove_target(name)
            except Exception as rollback_exc:
                rollback_errors.append(f"could not remove new {name}: {rollback_exc}")

        if unit_written:
            try:
                UNIT_FILE.unlink(missing_ok=True)
            except Exception as rollback_exc:
                rollback_errors.append(f"could not remove new systemd unit: {rollback_exc}")

        for name in reversed(backed_up):
            try:
                backup = backup_dir / name
                if backup.exists() or backup.is_symlink():
                    os.replace(backup, INSTALL_DIR / name)
            except Exception as rollback_exc:
                rollback_errors.append(f"could not restore {name}: {rollback_exc}")

        if unit_backed_up:
            try:
                os.replace(backup_dir / "service.unit", UNIT_FILE)
            except Exception as rollback_exc:
                rollback_errors.append(f"could not restore systemd unit: {rollback_exc}")

        reload_warning = reload_systemd(runner=runner, systemctl=SYSTEMCTL)
        if reload_warning:
            rollback_errors.append(reload_warning)

        if not enabled_before:
            disable_result = run_command(
                [SYSTEMCTL, "disable", f"{SERVICE_NAME}.service"],
                runner=runner,
            )
            if disable_result.returncode not in {0, 1, 4}:
                rollback_errors.append("could not restore the previous disabled service state")

        if active_before:
            try:
                start_unit(
                    f"{SERVICE_NAME}.service", runner=runner, systemctl=SYSTEMCTL
                )
            except Exception as rollback_exc:
                rollback_errors.append(f"could not restart previous service: {rollback_exc}")

        detail = f"{exc.__class__.__name__}: {exc}"
        if rollback_errors:
            # Keep the backup directory when rollback is incomplete so an
            # administrator can recover the remaining original files manually.
            detail += f"; rollback copies preserved at {stage_dir}"
            detail += "; rollback issues: " + "; ".join(rollback_errors)
        elif stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        raise RuntimeError(detail) from exc
