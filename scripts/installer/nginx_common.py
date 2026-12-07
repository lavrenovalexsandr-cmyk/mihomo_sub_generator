"""Shared implementation for Nginx and Let's Encrypt installer operations."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import venv
from pathlib import Path
from typing import Callable

from .commands import APT_GET, run_command

NGINX = "/usr/sbin/nginx"
SYSTEMCTL = "/usr/bin/systemctl"
CERTBOT_VENV = Path("/opt/mihomo-sub-generator/certbot")
WEBROOT = Path("/var/lib/mihomo-sub-generator-acme")
LE_CONFIG_DIR = Path("/etc/mihomo-sub-generator/letsencrypt")
LE_WORK_DIR = Path("/var/lib/mihomo-sub-generator/letsencrypt-work")
LE_LOGS_DIR = Path("/var/lib/mihomo-sub-generator/letsencrypt-logs")
RENEW_SERVICE = Path("/etc/systemd/system/mihomo-sub-generator-certbot-renew.service")
RENEW_TIMER = Path("/etc/systemd/system/mihomo-sub-generator-certbot-renew.timer")
DEPLOY_HOOK = Path("/usr/local/sbin/mihomo-sub-generator-cert-deploy")


def letsencrypt_args(config_dir: Path, work_dir: Path, logs_dir: Path) -> list[str]:
    return [
        "--config-dir", str(config_dir),
        "--work-dir", str(work_dir),
        "--logs-dir", str(logs_dir),
    ]


def render_deploy_hook() -> str:
    return "#!/bin/sh\nset -eu\n/usr/sbin/nginx -t\n/usr/bin/systemctl reload nginx\n"




def nginx_path(path: Path | str) -> str:
    """Safely represent a filesystem path as one Nginx configuration token."""
    value = str(path)
    if any(character in value for character in ("\\x00", "\\r", "\\n", "$")):
        raise ValueError("Certificate paths must not contain NUL, newline or Nginx variable characters")
    if re.fullmatch(r"[A-Za-z0-9_./+-]+", value):
        return value
    return '"' + value.replace("\\\\", "\\\\\\\\").replace('"', '\\"') + '"'

def validate_app_settings(port: int, ui_path: str) -> None:
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise ValueError("Invalid loopback application port")
    if not isinstance(ui_path, str) or not re.fullmatch(r"/[A-Za-z0-9_-]{24,64}/", ui_path):
        raise ValueError("Invalid administrative UI path")


def run_checked(
    command: list[str],
    *,
    timeout: int = 300,
    runner: Callable[..., subprocess.CompletedProcess] = run_command,
) -> subprocess.CompletedProcess:
    try:
        return runner(command, timeout=timeout, capture_output=True)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        detail = "; ".join(detail.splitlines()[-3:]) if detail else f"exit status {exc.returncode}"
        raise RuntimeError(f"{Path(command[0]).name} failed: {detail}") from exc


def nginx_dump(
    nginx_binary: str,
    runner: Callable[..., subprocess.CompletedProcess],
) -> str:
    result = runner([nginx_binary, "-T"])
    return result.stdout + "\n" + result.stderr


def write_atomic(path: Path, content: str, mode: int = 0o644) -> None:
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        temporary.unlink(missing_ok=True)
        raise


def install_certbot(
    venv_dir: Path,
    *,
    runner: Callable[..., subprocess.CompletedProcess],
    package_spec: str,
    minimum_version: tuple[int, int] | None = None,
    minimum_version_error: str = "Installed Certbot version is too old",
) -> Path:
    if not venv_dir.exists():
        venv.EnvBuilder(with_pip=True).create(venv_dir)
    certbot = venv_dir / "bin" / "certbot"
    pip = venv_dir / "bin" / "pip"
    runner([
        str(pip), "install", "--disable-pip-version-check", "--upgrade", package_spec
    ], timeout=900)
    version = runner([str(certbot), "--version"]).stdout.strip()
    if minimum_version is not None:
        match = re.search(r"(\d+)\.(\d+)", version)
        if not match:
            raise RuntimeError("Unable to verify Certbot version")
        installed = (int(match.group(1)), int(match.group(2)))
        if installed < minimum_version:
            raise RuntimeError(f"{version} {minimum_version_error}")
    return certbot


def install_renewal_units(
    certbot: Path,
    created_files: list[Path],
    *,
    le_args: list[str],
    service_path: Path,
    timer_path: Path,
    systemctl: str,
    service_description: str,
    timer_description: str,
    write_file: Callable[..., None],
    runner: Callable[..., subprocess.CompletedProcess],
) -> None:
    service = f"""[Unit]
Description={service_description}

[Service]
Type=oneshot
ExecStart={certbot} {" ".join(le_args)} renew --quiet
"""
    timer = f"""[Unit]
Description={timer_description}

[Timer]
OnCalendar=daily
RandomizedDelaySec=1h
Persistent=true

[Install]
WantedBy=timers.target
"""
    write_file(service_path, service)
    created_files.append(service_path)
    write_file(timer_path, timer)
    created_files.append(timer_path)
    runner([systemctl, "daemon-reload"])
    runner([systemctl, "enable", "--now", timer_path.name])


def ensure_nginx_installed(
    nginx_binary: str,
    apt_get: str,
    runner: Callable[..., subprocess.CompletedProcess],
) -> bool:
    nginx_was_installed = Path(nginx_binary).is_file()
    if not nginx_was_installed:
        answer = input(
            "Nginx is not installed. Install the Ubuntu/Debian nginx package? "
            "[y/N] (enter y or n; Enter = n): "
        ).strip().lower()
        if answer not in {"y", "yes"}:
            raise RuntimeError("Nginx installation was declined; aborting the initial installation")
        runner([apt_get, "update"], timeout=900)
        runner([apt_get, "install", "-y", "nginx"], timeout=900)
    return nginx_was_installed


def ensure_paths_absent(paths: tuple[Path, ...], message: str) -> None:
    for path in paths:
        if path.exists() or path.is_symlink():
            raise RuntimeError(f"{message}: {path}")


def create_acme_directories(
    config_dir: Path,
    work_dir: Path,
    logs_dir: Path,
    webroot: Path,
    created_directories: list[Path],
) -> None:
    for directory, mode in (
        (config_dir, 0o700),
        (work_dir, 0o700),
        (logs_dir, 0o700),
        (webroot, 0o755),
    ):
        directory.mkdir(mode=mode, parents=False, exist_ok=False)
        # mkdir(mode=...) is filtered by the process umask. Enforce the
        # intended permissions explicitly, especially for the public ACME
        # webroot that Nginx must be able to traverse.
        os.chmod(directory, mode)
        created_directories.append(directory)

    well_known = webroot / ".well-known"
    well_known.mkdir(mode=0o755, exist_ok=False)
    os.chmod(well_known, 0o755)
    created_directories.append(well_known)

    challenge = well_known / "acme-challenge"
    challenge.mkdir(mode=0o755, exist_ok=False)
    os.chmod(challenge, 0o755)
