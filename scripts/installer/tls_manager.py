"""Shared TLS setup orchestration for IP and domain Nginx configurations."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Callable

from . import nginx_common


def configure_tls(
    *,
    host: str,
    mode: str,
    nginx_binary: str,
    systemctl: str,
    apt_get: str,
    managed_conf: Path,
    le_config_dir: Path,
    le_work_dir: Path,
    le_logs_dir: Path,
    webroot: Path,
    deploy_hook: Path,
    renew_service: Path,
    renew_timer: Path,
    le_args: list[str],
    runner: Callable[..., subprocess.CompletedProcess],
    select_certificate: Callable[[str, str], object | None],
    selected_certificate: object | None = None,
    check_topology: Callable[[], None],
    render_http: Callable[[], str],
    render_https: Callable[..., str],
    install_certbot: Callable[[], Path],
    build_certbot_args: Callable[[Path], list[str]],
    issue_certificate: Callable[[Path, list[str], str], None],
    validate_certificate: Callable[[Path, str], None],
    build_probe: Callable[[bool], list[str]],
    install_renewal: Callable[[Path, list[Path]], None],
    render_deploy_hook: Callable[[], str],
    config_manager,
) -> Path:
    """Run the common Nginx/ACME lifecycle; callers supply IP/domain specifics."""
    nginx_common.ensure_nginx_installed(nginx_binary, apt_get, runner)
    if not Path(nginx_binary).is_file() or not Path(systemctl).is_file():
        raise RuntimeError("Nginx or systemd is unavailable")

    # Check topology before changing service state or creating files.
    check_topology()
    if selected_certificate is None:
        selected_certificate = select_certificate(mode, host)
    use_letsencrypt = selected_certificate is None

    if use_letsencrypt:
        nginx_common.ensure_paths_absent(
            (le_config_dir, le_work_dir, le_logs_dir, webroot),
            "An existing Certbot certificate path would conflict",
        )
        nginx_common.ensure_paths_absent(
            (deploy_hook, renew_service, renew_timer),
            "Refusing to overwrite existing renewal path",
        )

    nginx_was_active = subprocess.run(
        [systemctl, "is-active", "--quiet", "nginx"], check=False
    ).returncode == 0
    nginx_was_enabled = subprocess.run(
        [systemctl, "is-enabled", "--quiet", "nginx"], check=False
    ).returncode == 0

    created_directories: list[Path] = []
    created_files: list[Path] = []
    nginx_started_by_installer = False
    nginx_enabled_by_installer = False
    renewal_timer_enable_attempted = False
    certbot: Path | None = None
    certificate_issued = False

    try:
        if use_letsencrypt:
            nginx_common.create_acme_directories(
                le_config_dir, le_work_dir, le_logs_dir, webroot,
                created_directories,
            )
            config_manager.install(managed_conf, render_http())
        else:
            config_manager.install(
                managed_conf,
                render_https(
                    certificate=selected_certificate.certificate,
                    private_key=selected_certificate.private_key,
                    acme_enabled=False,
                ),
            )
        created_files.append(managed_conf)

        if not nginx_was_active:
            nginx_started_by_installer = True
            nginx_enabled_by_installer = not nginx_was_enabled
            runner([systemctl, "enable", "--now", "nginx"])

        if use_letsencrypt:
            certbot = install_certbot()
            nginx_common.write_atomic(deploy_hook, render_deploy_hook(), 0o750)
            created_files.append(deploy_hook)
            certbot_args = build_certbot_args(certbot)
            issue_certificate(certbot, certbot_args, host)
            certificate_issued = True

            certificate = le_config_dir / "live" / host / "fullchain.pem"
            private_key = le_config_dir / "live" / host / "privkey.pem"
            if not certificate.is_file() or not private_key.is_file():
                raise RuntimeError(
                    f"Certbot did not create the expected {mode} certificate and key"
                )
            validate_certificate(certificate, host)
            config_manager.update(
                managed_conf,
                render_https(certificate=certificate, private_key=private_key),
            )

        runner(build_probe(use_letsencrypt), timeout=20)
        if use_letsencrypt:
            renewal_timer_enable_attempted = True
            install_renewal(certbot, created_files)

    except Exception:
        if renewal_timer_enable_attempted:
            subprocess.run(
                [systemctl, "disable", "--now", renew_timer.name],
                check=False, capture_output=True, text=True,
            )
        if certificate_issued and certbot is not None:
            subprocess.run(
                [str(certbot), *le_args, "delete", "--non-interactive",
                 "--cert-name", host],
                check=False, capture_output=True, text=True, timeout=120,
            )
        if managed_conf in created_files:
            config_manager.remove(managed_conf)
            created_files.remove(managed_conf)
        for created_file in reversed(created_files):
            created_file.unlink(missing_ok=True)
        for directory in reversed(created_directories):
            shutil.rmtree(directory, ignore_errors=True)
        subprocess.run(
            [systemctl, "daemon-reload"],
            check=False, capture_output=True, text=True,
        )
        if nginx_started_by_installer:
            subprocess.run(
                [systemctl, "stop", "nginx"],
                check=False, capture_output=True, text=True,
            )
        if nginx_enabled_by_installer:
            subprocess.run(
                [systemctl, "disable", "nginx"],
                check=False, capture_output=True, text=True,
            )
        raise

    return managed_conf
