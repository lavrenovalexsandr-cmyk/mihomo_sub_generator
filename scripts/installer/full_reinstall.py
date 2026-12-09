"""Full Reinstall orchestration with infrastructure verification and safe defaults.

The full operation refreshes the complete application runtime, repairs only a
missing Python venv prerequisite, and verifies (but never rewrites) existing
TLS/Nginx integration. Persistent data, secrets, certificates and access
identity remain untouched.
"""
from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .reinstall import (
    ReinstallPreflight,
    ReinstallResult,
    execute_partial_reinstall,
    resolve_reinstall_preflight,
)
from .settings import (
    APT_GET,
    CERTBOT_VENV,
    DEPLOY_HOOK,
    LE_CONFIG_DIR,
    LE_LOGS_DIR,
    LE_WORK_DIR,
    MANAGED_MARKER,
    NGINX,
    NGINX_CONFIG_DIR,
    RENEW_SERVICE,
    RENEW_TIMER,
    WEBROOT,
)


@dataclass(frozen=True)
class FullReinstallPreflight:
    """Read-only facts and required repairs for a full application refresh."""

    application: ReinstallPreflight
    install_python_venv: bool
    managed_nginx_config: Path | None
    certbot_renewal_configured: bool


@dataclass(frozen=True)
class FullReinstallResult:
    """Full Reinstall result, including additive prerequisite repairs."""

    preserved: tuple[str, ...]
    repaired: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


def _run(
    command: list[str],
    *,
    runner: Callable[..., subprocess.CompletedProcess],
    timeout: int = 60,
) -> subprocess.CompletedProcess:
    return runner(
        command,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _detail(result: subprocess.CompletedProcess) -> str:
    return (result.stderr or result.stdout or "command failed").strip()


def _regular_file(path: Path, label: str) -> str:
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"{label} is missing or is not a regular non-symlink file: {path}")
    return path.read_text(encoding="utf-8")


def resolve_full_reinstall_preflight(
    source_dir: Path,
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    application_preflight: Callable[[Path], ReinstallPreflight] = resolve_reinstall_preflight,
    python_executable: str = sys.executable,
) -> FullReinstallPreflight:
    """Inspect all managed layers without changing files, packages or services."""
    application = application_preflight(source_dir)

    ensurepip = _run(
        [python_executable, "-m", "ensurepip", "--version"],
        runner=runner,
    )
    install_python_venv = ensurepip.returncode != 0
    if install_python_venv:
        ensurepip_detail = _detail(ensurepip).casefold()
        if "ensurepip" not in ensurepip_detail:
            raise RuntimeError(
                "Could not verify Python virtualenv support; refusing to guess that "
                f"installing python3-venv will fix it: {_detail(ensurepip)}"
            )
    if install_python_venv and (not Path(APT_GET).is_file() or not os.access(APT_GET, os.X_OK)):
        raise RuntimeError(
            "Python virtualenv support is unavailable and apt-get is not installed; "
            "cannot safely perform Full Reinstall"
        )

    nginx_config: Path | None = None
    configured_nginx = application.state.nginx_config_file
    if configured_nginx:
        nginx_config = Path(configured_nginx)
        if (
            not nginx_config.is_absolute()
            or nginx_config.parent != NGINX_CONFIG_DIR
            or nginx_config.suffix != ".conf"
        ):
            raise RuntimeError("Installer state points outside the dedicated Nginx conf.d location")
        if NGINX_CONFIG_DIR.is_symlink() or not NGINX_CONFIG_DIR.is_dir():
            raise RuntimeError("Managed Nginx configuration directory is missing or unsafe")
        nginx_text = _regular_file(nginx_config, "Managed Nginx configuration")
        if MANAGED_MARKER not in nginx_text:
            raise RuntimeError("Managed Nginx configuration ownership marker is missing")
        if (
            application.state.access_host not in nginx_text
            or application.state.ui_path not in nginx_text
            or f"proxy_pass http://127.0.0.1:{application.state.internal_port};" not in nginx_text
        ):
            raise RuntimeError(
                "Managed Nginx configuration does not match the saved access host, UI path and listener port"
            )
        if not Path(NGINX).is_file() or not os.access(NGINX, os.X_OK):
            raise RuntimeError(
                "Installer-managed Nginx configuration exists, but the Nginx executable is missing"
            )
        nginx_test = _run([NGINX, "-t"], runner=runner, timeout=30)
        if nginx_test.returncode != 0:
            raise RuntimeError(
                "Existing Nginx configuration is invalid; refusing Full Reinstall without "
                f"changing the web stack: {_detail(nginx_test)}"
            )

    renewal_service_exists = RENEW_SERVICE.exists() or RENEW_SERVICE.is_symlink()
    renewal_timer_exists = RENEW_TIMER.exists() or RENEW_TIMER.is_symlink()
    if renewal_service_exists != renewal_timer_exists:
        raise RuntimeError(
            "Certbot renewal service/timer installation is incomplete; "
            "refusing to alter certificate infrastructure automatically"
        )

    renewal_configured = renewal_service_exists and renewal_timer_exists
    if renewal_configured:
        service_text = _regular_file(RENEW_SERVICE, "Certbot renewal service")
        timer_text = _regular_file(RENEW_TIMER, "Certbot renewal timer")
        if "[Service]" not in service_text or "ExecStart=" not in service_text:
            raise RuntimeError("Certbot renewal service is missing its expected Service/ExecStart directives")
        if "[Timer]" not in timer_text or "OnCalendar=" not in timer_text:
            raise RuntimeError("Certbot renewal timer is missing its expected Timer/OnCalendar directives")
        certbot = CERTBOT_VENV / "bin" / "certbot"
        if (
            CERTBOT_VENV.is_symlink()
            or not CERTBOT_VENV.is_dir()
            or certbot.parent.is_symlink()
            or not certbot.parent.is_dir()
            or certbot.is_symlink()
            or not certbot.is_file()
            or not os.access(certbot, os.X_OK)
        ):
            raise RuntimeError(
                "Certbot renewal units exist but the managed Certbot executable is missing; "
                "refusing to leave a broken renewal timer"
            )
        if str(certbot) not in service_text:
            raise RuntimeError(
                "Certbot renewal service does not reference this installation's managed Certbot; "
                "refusing to overwrite an unfamiliar unit"
            )

        for directory, label in (
            (LE_CONFIG_DIR, "Let's Encrypt configuration/certificates"),
            (LE_WORK_DIR, "Let's Encrypt work directory"),
            (LE_LOGS_DIR, "Let's Encrypt logs directory"),
            (WEBROOT, "ACME webroot"),
        ):
            if directory.is_symlink() or not directory.is_dir():
                raise RuntimeError(
                    f"Certbot renewal is configured but {label} is missing or unsafe: {directory}"
                )

        hook_text = _regular_file(DEPLOY_HOOK, "Certificate deploy hook")
        if not hook_text.strip() or not os.access(DEPLOY_HOOK, os.X_OK):
            raise RuntimeError(
                "Certbot renewal is configured but the certificate deploy hook is empty or not executable"
            )

        live_dir = LE_CONFIG_DIR / "live" / application.state.access_host
        certificate = live_dir / "fullchain.pem"
        private_key = live_dir / "privkey.pem"
        for path, label in (
            (certificate, "Let's Encrypt full-chain certificate"),
            (private_key, "Let's Encrypt private key"),
        ):
            # Certbot's live/ entries are expected to be symlinks into archive/.
            # Resolve them and ensure they remain inside this managed lineage.
            try:
                resolved = path.resolve(strict=True)
                resolved.relative_to(LE_CONFIG_DIR.resolve(strict=True))
            except (OSError, ValueError) as exc:
                raise RuntimeError(
                    f"Certbot renewal is configured but {label} is missing or escapes the managed directory: {path}"
                ) from exc
            if not resolved.is_file():
                raise RuntimeError(f"{label} is not a regular file: {path}")

    return FullReinstallPreflight(
        application=application,
        install_python_venv=install_python_venv,
        managed_nginx_config=nginx_config,
        certbot_renewal_configured=renewal_configured,
    )


def execute_full_reinstall(
    validated: FullReinstallPreflight,
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    partial_executor: Callable[..., ReinstallResult] = execute_partial_reinstall,
    **partial_options,
) -> FullReinstallResult:
    """Repair a missing venv prerequisite, then transactionally refresh the app.

    APT changes are additive only: no package upgrade, removal, Nginx install,
    Certbot issuance, certificate renewal, firewall change or TLS rewrite.
    """
    repaired: list[str] = []
    if validated.install_python_venv:
        update = _run([APT_GET, "update"], runner=runner, timeout=900)
        if update.returncode != 0:
            raise RuntimeError(f"APT index update failed: {_detail(update)}")
        install = _run(
            [APT_GET, "install", "-y", "python3-venv"],
            runner=runner,
            timeout=900,
        )
        if install.returncode != 0:
            raise RuntimeError(f"Installing python3-venv failed: {_detail(install)}")
        repaired.append("python3-venv (installed because virtualenv support was missing)")

    try:
        result = partial_executor(
            validated.application,
            runner=runner,
            **partial_options,
        )
    except Exception as exc:
        if repaired:
            raise RuntimeError(
                f"{exc.__class__.__name__}: {exc}; the additive python3-venv prerequisite "
                "was installed successfully and remains installed"
            ) from exc
        raise
    return FullReinstallResult(
        preserved=result.preserved,
        repaired=tuple(repaired),
        warnings=result.warnings,
    )
