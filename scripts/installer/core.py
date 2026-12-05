#!/usr/bin/env python3
"""Initial application deployment for Ubuntu 24.04 and Debian 12/13.

Default mode is a read-only plan. Pass --apply to make host changes.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import grp
import os
import pwd
import re
import secrets
import shutil
import socket
import subprocess
import stat
import sys
import time
import urllib.error
import urllib.request
import venv
from datetime import datetime, timezone
from dataclasses import replace
from pathlib import Path

from .commands import run_command
from .preflight import check_target, check_domain_matches_ip, collect_platform_checks, detect_public_ipv4
from .nginx_ip import validate_ipv4
from .nginx_domain import validate_domain
from .nginx_shared import NGINX, BACKUP_FILE, configure_nginx_route, rollback_nginx_route, update_nginx_route
from .nginx_vhost import apply_nginx_vhost, remove_nginx_vhost
from .certbot import obtain_certificate, certificate_name, renewal_timer_status, renew_certificate
from .state import InstallState, load_state, save_state
from .file_ops import atomic_write_text, restore_tree, write_new_text


APP_NAME = "mihomo-sub-generator"
SERVICE_NAME = APP_NAME
SERVICE_USER = APP_NAME
SERVICE_GROUP = APP_NAME
INSTALL_DIR = Path("/opt") / APP_NAME
STATE_DIR = Path("/var/lib") / APP_NAME
CONFIG_DIR = Path("/etc") / APP_NAME
STATE_FILE = CONFIG_DIR / "install.json"
ENV_FILE = CONFIG_DIR / "app.env"
UNIT_FILE = Path("/etc/systemd/system") / f"{SERVICE_NAME}.service"
SYSTEMCTL = "/usr/bin/systemctl"
USERADD = "/usr/sbin/useradd"
APT_GET = "/usr/bin/apt-get"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,64}$")
IGNORED_SOURCE = shutil.ignore_patterns(
    ".git", ".venv", "venv", "__pycache__", "*.pyc", ".env", ".env.*",
    "data", "backups", ".pytest_cache", ".mypy_cache",
)


def validate_admin_username(value: str) -> str:
    if not USERNAME_RE.fullmatch(value):
        raise ValueError("Username must be 3-64 characters: letters, digits, dot, underscore or hyphen")
    return value


def validate_admin_password(value: str) -> str:
    if len(value) < 14:
        raise ValueError("Password must contain at least 14 characters")
    if any(char in value for char in ("\x00", "\r", "\n")):
        raise ValueError("Password must not contain NUL or newline characters")
    return value


def choose_loopback_port() -> int:
    """Ask the kernel for an unused high port on IPv4 loopback."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def generate_ui_path() -> str:
    return f"/{secrets.token_urlsafe(24)}/"


def systemd_environment_value(value: str) -> str:
    """Quote one value for systemd EnvironmentFile syntax, not shell syntax."""
    if any(char in value for char in ("\x00", "\r", "\n")):
        raise ValueError("Environment values cannot contain NUL or newline characters")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_environment(values: dict[str, str]) -> str:
    return "".join(f"{key}={systemd_environment_value(value)}\n" for key, value in values.items())


def render_service(port: int, root_path: str) -> str:
    """Render the systemd unit with Uvicorn's ASGI root_path configuration."""
    if not re.fullmatch(r"/[A-Za-z0-9_-]{32}", root_path):
        raise ValueError("Invalid application root path")
    return f"""[Unit]
Description=Mihomo Subscription Generator
After=network.target

[Service]
Type=simple
User={SERVICE_USER}
Group={SERVICE_GROUP}
WorkingDirectory={INSTALL_DIR}
EnvironmentFile={ENV_FILE}
ExecStart={INSTALL_DIR}/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port {port} --root-path {root_path}
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths={STATE_DIR}

[Install]
WantedBy=multi-user.target
"""


def _run(command: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess:
    return run_command(command, timeout=timeout)


def _validate_service_entrypoint() -> Path:
    """Fail before systemd if the unprivileged service user cannot execute uvicorn."""
    venv_dir = INSTALL_DIR / ".venv"
    bin_dir = venv_dir / "bin"
    entrypoint = bin_dir / "uvicorn"

    for directory in (INSTALL_DIR, venv_dir, bin_dir):
        try:
            mode = directory.stat().st_mode
        except OSError as exc:
            raise RuntimeError(f"Cannot inspect Python environment directory {directory}: {exc}") from exc
        if not stat.S_ISDIR(mode) or not (mode & stat.S_IXOTH):
            raise RuntimeError(
                f"Service user {SERVICE_USER!r} cannot traverse {directory}; "
                "the directory must grant execute permission to the service user"
            )

    try:
        mode = entrypoint.stat().st_mode
    except OSError as exc:
        raise RuntimeError(f"Python service entrypoint is missing or inaccessible: {entrypoint}: {exc}") from exc
    required = stat.S_IROTH | stat.S_IXOTH
    if not stat.S_ISREG(mode) or (mode & required) != required:
        raise RuntimeError(
            f"Service user {SERVICE_USER!r} cannot read and execute {entrypoint}; "
            "the entrypoint must grant read and execute permissions to the service user"
        )
    return entrypoint


def _create_venv_and_install_requirements() -> None:
    """Build a root-owned venv that the dedicated, unprivileged service can execute.

    The bootstrap deliberately uses umask 077 for its temporary download. Restore
    conventional 0755/0644 creation permissions only while building the venv.
    """
    previous_umask = os.umask(0o022)
    try:
        venv.EnvBuilder(with_pip=True, clear=False, symlinks=True).create(INSTALL_DIR / ".venv")
        pip = INSTALL_DIR / ".venv" / "bin" / "pip"
        _run([str(pip), "install", "--disable-pip-version-check", "-r",
              str(INSTALL_DIR / "requirements.txt")], timeout=900)
    finally:
        os.umask(previous_umask)


def _print_service_start_diagnostics() -> None:
    """Print systemd's status and recent journal before rollback removes the unit."""
    commands = (
        ([SYSTEMCTL, "status", f"{SERVICE_NAME}.service", "--no-pager", "-l"], "systemctl status"),
        (["/usr/bin/journalctl", "-u", f"{SERVICE_NAME}.service", "-n", "50",
          "--no-pager", "-o", "short-precise"], "recent service journal"),
    )
    print("\nService startup diagnostics (captured before installer rollback):", file=sys.stderr)
    for command, label in commands:
        try:
            result = subprocess.run(
                command, check=False, capture_output=True, text=True, timeout=20
            )
            output = (result.stdout or result.stderr or "").strip()
        except (OSError, subprocess.SubprocessError) as exc:
            output = f"Could not collect {label}: {exc.__class__.__name__}: {exc}"
        if output:
            print(f"--- {label} ---\n{output}", file=sys.stderr)


def _preflight_for_apply() -> None:
    try:
        checks = collect_platform_checks(strict_os_release=True)
    except OSError as exc:
        raise RuntimeError("Cannot read /etc/os-release") from exc
    if not checks[0].ok:
        raise RuntimeError("Supported systems are Ubuntu 24.04 and Debian 12/13 only")
    if not checks[1].ok:
        raise RuntimeError("Supported architectures are amd64 and arm64 only")
    if not checks[2].ok:
        raise RuntimeError("Python 3.11 or newer is required to run the installer")
    for path in (INSTALL_DIR, STATE_DIR, CONFIG_DIR, UNIT_FILE, STATE_FILE, ENV_FILE):
        if path.exists():
            raise RuntimeError(f"Refusing to overwrite existing path: {path}")
    if not Path(SYSTEMCTL).is_file() or not Path(USERADD).is_file() or not Path(APT_GET).is_file():
        raise RuntimeError("systemctl, useradd and apt-get are required")
    try:
        pwd.getpwnam(SERVICE_USER)
    except KeyError:
        pass
    else:
        raise RuntimeError(f"System account {SERVICE_USER!r} already exists; refusing to reuse it")


def _ask_access_target(
    current_mode: str | None = None, current_host: str | None = None
) -> tuple[str, str]:
    """Choose a public target, optionally keeping the saved installation target."""
    keep_current = current_mode in {"ip", "domain"} and bool(current_host)
    while True:
        if keep_current:
            print("\nAdministrative UI access mode:")
            print(f"  1) Keep current target ({current_mode}: {current_host})")
            print("  2) Change to an IP address")
            print("  3) Change to a domain name")
            mode = input("Choose [1/2/3] (Enter = 1): ").strip().casefold()
            if mode in {"", "1", "keep", "current"}:
                return current_mode, current_host
            if mode in {"2", "ip", "ip only"}:
                mode = "1"
            elif mode in {"3", "domain", "dns"}:
                mode = "2"
            else:
                print("Invalid choice. Enter 1, 2 or 3.")
                continue
        else:
            print("Administrative UI access mode:")
            print("  1) IP address")
            print("  2) Domain name")
            mode = input("Choose access mode [1/2] (enter 1 or 2; no default): ").strip().casefold()

        if mode in {"2", "domain", "dns"}:
            host = input("Public domain name (example: panel.example.com): ").strip()
            try:
                host = validate_domain(host)
            except ValueError as exc:
                print(f"Invalid domain: {exc}")
                continue
            result = check_target(host, None)
            if not result or not result.ok:
                print(f"Invalid domain: {result.detail if result else 'not provided'}")
                continue
            server_ip = detect_public_ipv4()
            if server_ip:
                match = check_domain_matches_ip(host, server_ip)
                if not match.ok:
                    print(f"WARNING: {match.detail}")
                    answer = input("Continue with this domain anyway? [y/N]: ").strip().casefold()
                    if answer not in {"y", "yes"}:
                        continue
                else:
                    print(f"Domain check passed: {match.detail}")
            else:
                print("WARNING: Could not determine the VPS public IPv4; domain-to-server matching was skipped.")
            return "domain", host

        if mode not in {"1", "ip", "ip only"}:
            print("Invalid choice. Enter 1 for IP address or 2 for domain name.")
            continue

        suggested_ip = detect_public_ipv4()
        if suggested_ip:
            print(f"Detected VPS public IPv4: {suggested_ip}")
            host = input(f"Public IPv4 address [{suggested_ip}]: ").strip() or suggested_ip
        else:
            print("Could not automatically determine the VPS public IPv4.")
            host = input("Public IPv4 address (example: 203.0.113.10): ").strip()
        result = check_target(None, host)
        if result and result.ok:
            try:
                return "ip", validate_ipv4(host)
            except ValueError as exc:
                print(f"Invalid IP: {exc}")
                continue
        print(f"Invalid IP: {result.detail if result else 'not provided'}")

def _ask_web_setup() -> str:
    while True:
        print("\nExternal web access:")
        print("  1) Configure a dedicated Nginx HTTPS virtual host (Let's Encrypt or existing certificate)")
        print("  2) Skip web-server configuration (install service without public access)")
        print("  3) Cancel the installation")
        choice = input("Choose [1/2/3] (Enter = 2): ").strip().lower()
        if choice in {"1", "auto", "automatic"}:
            return "automatic"
        if choice in {"", "2", "skip"}:
            return "skip"
        if choice in {"3", "cancel", "q"}:
            return "cancel"
        print("Invalid choice. Enter 1, 2 or 3.")


def _ensure_nginx_for_automatic_setup() -> bool:
    """Offer to install Nginx when automatic web integration was explicitly selected.

    Returns True only when this call installed Nginx. The installer creates its
    own vhost but never issues, replaces, or renews the administrator certificate.
    """
    if Path(NGINX).is_file():
        return False

    print("\nNginx is not installed.")
    print("Automatic web setup requires Nginx. The installer can install the Nginx package.")
    print("After Nginx is ready, you can obtain a Let's Encrypt certificate or provide existing certificate and key.")
    answer = input("Install Nginx now? [Y/n] (Enter = yes): ").strip().casefold()
    if answer in {"n", "no"}:
        raise RuntimeError("Nginx installation was declined")

    _run([APT_GET, "install", "-y", "nginx"], timeout=900)
    if not Path(NGINX).is_file():
        raise RuntimeError("Nginx package installation completed, but the nginx executable was not found")

    _run([SYSTEMCTL, "enable", "--now", "nginx"], timeout=120)
    _run([SYSTEMCTL, "is-active", "--quiet", "nginx"], timeout=30)
    print("Nginx was installed, enabled, and started.")
    print("Nginx is ready. The installer can now configure its dedicated virtual host.")
    return True


def _ask_tls_certificate_paths(access_mode: str = "domain", access_host: str = "example.invalid") -> tuple[str, str]:
    """Obtain/reuse a Let's Encrypt certificate or accept administrator-provided paths."""
    while True:
        print("\\nTLS certificate setup:")
        print("  1) Obtain or reuse a Let's Encrypt certificate (automatic renewal)")
        print("  2) Use an existing certificate and private key")
        print("  3) Cancel HTTPS setup")
        choice = input("Choose [1/2/3] (Enter = 1): ").strip() or "1"

        if choice == "1":
            _ensure_nginx_for_automatic_setup()
            certificate, key, _name = obtain_certificate(access_mode, access_host)
            active, timer = renewal_timer_status()
            if not active:
                raise RuntimeError(
                    "The certificate was issued, but no active Certbot renewal timer was detected. "
                    "Enable the Certbot renewal timer before relying on automatic renewal."
                )
            print(f"Certbot automatic renewal timer: {timer}")
            return certificate, key
        if choice == "2":
            certificate = input("Full-chain certificate path: ").strip()
            key = input("Private key path: ").strip()
            if not certificate or not key:
                print("Both TLS certificate and private key paths are required.")
                continue
            return certificate, key
        if choice == "3":
            raise RuntimeError("HTTPS setup was cancelled by the user")
        print("Invalid choice. Select 1, 2, or 3.")


def _tls_state_fields(certificate: str, access_mode: str, access_host: str) -> dict:
    expected_live = f"/etc/letsencrypt/live/{certificate_name(access_mode, access_host)}/"
    if str(certificate).startswith(expected_live):
        return {
            "nginx_certificate_source": "letsencrypt",
            "certbot_certificate_name": certificate_name(access_mode, access_host),
        }
    return {"nginx_certificate_source": "existing", "certbot_certificate_name": None}


def _configure_automatic_nginx_route(
    access_mode: str, access_host: str, port: int, ui_path: str,
    certificate: str, certificate_key: str, *, previous: dict | None = None,
) -> tuple[str, str]:
    """Create/update only the standalone installer-owned Nginx virtual host."""
    _ensure_nginx_for_automatic_setup()
    source = _tls_state_fields(certificate, access_mode, access_host)["nginx_certificate_source"]
    return apply_nginx_vhost(
        access_mode, access_host, port, ui_path, certificate, certificate_key,
        previous=previous, certificate_source=source,
    )


def _manual_proxy_instructions(port: int, ui_path: str) -> None:
    print("\nManual Nginx integration:")
    print("Paste the following locations directly inside the existing matching HTTPS server block.")
    print("Do not replace the root location or any existing routes.")
    print(f"location = {ui_path.rstrip('/')} {{")
    print("    access_log off;")
    print(f"    return 301 {ui_path};")
    print("}")
    print(f"location ^~ {ui_path} {{")
    print("    access_log off;")
    print(f"    proxy_pass http://127.0.0.1:{port};")
    print("    proxy_http_version 1.1;")
    print("    proxy_set_header Host $host;")
    print("    proxy_set_header X-Real-IP $remote_addr;")
    print("    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;")
    print("    proxy_set_header X-Forwarded-Proto https;")
    print("    proxy_redirect off;")
    print("}")
    print("Validate with nginx -t, then reload Nginx.")



def _ask_credentials() -> tuple[str, str]:
    while True:
        try:
            username = validate_admin_username(input("Administrative username: ").strip())
            password = validate_admin_password(getpass.getpass("Administrative password: "))
            confirmation = getpass.getpass("Repeat password: ")
            if not secrets.compare_digest(password, confirmation):
                raise ValueError("Passwords do not match")
            return username, password
        except ValueError as exc:
            print(f"Invalid credentials: {exc}")


def _create_account() -> tuple[int, int]:
    _run([USERADD, "--system", "--user-group", "--home-dir", str(STATE_DIR),
          "--no-create-home", "--shell", "/usr/sbin/nologin", SERVICE_USER])
    account = pwd.getpwnam(SERVICE_USER)
    return account.pw_uid, account.pw_gid


def _remove_service_account(*, strict_user_removal: bool, warn_group_removal: bool) -> None:
    """Remove the dedicated user/group with caller-selected rollback strictness."""
    userdel = ["/usr/sbin/userdel", SERVICE_USER]
    if strict_user_removal:
        _run(userdel, timeout=30)
    else:
        subprocess.run(
            userdel, check=False, capture_output=True, text=True, timeout=30
        )

    try:
        grp.getgrnam(SERVICE_GROUP)
    except KeyError:
        return

    result = subprocess.run(
        ["/usr/sbin/groupdel", SERVICE_GROUP],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if warn_group_removal and result.returncode != 0:
        print(f"Warning: could not remove the now-unused group {SERVICE_GROUP!r}.")


def _validate_source_tree(source_dir: Path) -> Path:
    """Resolve and validate the exact source payload shared by install and reinstall."""
    source_dir = source_dir.resolve()
    required = (
        source_dir / "app" / "main.py",
        source_dir / "requirements.txt",
        source_dir / "templates" / "by_Lavrenov.yaml",
    )
    if not all(path.is_file() for path in required):
        raise RuntimeError(
            "Source directory must contain app/main.py, requirements.txt, "
            "and templates/by_Lavrenov.yaml"
        )
    return source_dir



def install(source_dir: Path, username: str, password: str, access_mode: str, access_host: str) -> None:
    """Perform a first install. Existing product paths are never overwritten."""
    if access_mode not in {"ip", "domain"}:
        raise RuntimeError("Access mode must be ip or domain")
    if access_mode == "domain":
        access_host = validate_domain(access_host)
    username = validate_admin_username(username)
    password = validate_admin_password(password)
    _preflight_for_apply()
    source_dir = _validate_source_tree(source_dir)
    target = check_target(access_host if access_mode == "domain" else None,
                          access_host if access_mode == "ip" else None)
    if target is None or not target.ok:
        raise RuntimeError(target.detail if target else "Invalid access target")

    port = choose_loopback_port()
    ui_path = generate_ui_path()
    environment = _fresh_environment(username, password, port, ui_path)
    state = InstallState(
        schema_version=1,
        access_mode=access_mode,
        access_host=access_host,
        internal_port=port,
        ui_path=ui_path,
        created_at=datetime.now(timezone.utc).isoformat(),
    )

    created_account = False
    created_paths: list[Path] = []
    unit_installed = False
    try:
        # python3-venv is not guaranteed to be present on minimal Ubuntu/Debian images.
        _run([APT_GET, "update"], timeout=900)
        _run([APT_GET, "install", "-y", "python3-venv"], timeout=900)
        uid, gid = _create_account()
        created_account = True

        for directory, mode, owner, group in (
            (INSTALL_DIR, 0o755, 0, 0),
            (STATE_DIR, 0o750, uid, gid),
            (STATE_DIR / "generated", 0o700, uid, gid),
            (CONFIG_DIR, 0o750, 0, gid),
        ):
            directory.mkdir(mode=mode, parents=False, exist_ok=False)
            created_paths.append(directory)
            os.chown(directory, owner, group)
            os.chmod(directory, mode)

        _copy_application_source(source_dir, replace_templates=True)
        _create_venv_and_install_requirements()
        _validate_service_entrypoint()

        write_new_text(ENV_FILE, render_environment(environment), 0o640, 0, gid)
        created_paths.append(ENV_FILE)
        save_state(STATE_FILE, state)
        created_paths.append(STATE_FILE)

        write_new_text(UNIT_FILE, render_service(port, ui_path.rstrip("/")), 0o644, 0, 0)
        created_paths.append(UNIT_FILE)
        unit_installed = True
        _activate_and_check_service(port)

        web_choice = _ask_web_setup()
        if web_choice == "cancel":
            raise RuntimeError("Installation cancelled by user")
        nginx_server_file = None
        nginx_include_file = None
        if web_choice == "automatic":
            try:
                certificate, certificate_key = _ask_tls_certificate_paths(access_mode, access_host)
                route = _configure_automatic_nginx_route(
                    access_mode, access_host, port, ui_path, certificate, certificate_key
                )
                if route is None:
                    web_choice = "skip"
                else:
                    nginx_server_file, nginx_include_file = route
                    state = replace(
                        state,
                        nginx_config_file=nginx_server_file,
                        nginx_enabled_file=nginx_include_file,
                        nginx_certificate_file=certificate,
                        nginx_key_file=certificate_key,
                        **_tls_state_fields(certificate, access_mode, access_host),
                    )
                    try:
                        save_state(STATE_FILE, state)
                    except Exception:
                        remove_nginx_vhost(state.to_dict())
                        raise
            except Exception as exc:
                print(f"Automatic Nginx integration was not applied: {exc}")
                print("No unrelated Nginx configuration file should be changed.")
                fallback = input("Continue with the service installed but without public web access? [Y/n] (Enter = yes): ").strip().lower()
                if fallback in {"n", "no", "cancel"}:
                    raise RuntimeError("Installation cancelled after automatic web integration could not be completed") from exc
                web_choice = "skip"
    except Exception:
        if unit_installed:
            # Also remove an enable symlink if enable succeeded but start/health failed.
            subprocess.run([SYSTEMCTL, "disable", "--now", f"{SERVICE_NAME}.service"],
                           check=False, text=True, timeout=30)
        if unit_installed:
            subprocess.run([SYSTEMCTL, "daemon-reload"], check=False, text=True, timeout=30)
        for path in reversed(created_paths):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        if created_account:
            _remove_service_account(
                strict_user_removal=False, warn_group_removal=False
            )
        raise

    print("Installation core deployed successfully.")
    print(f"Service: {SERVICE_NAME}.service")
    print(f"Internal listener: 127.0.0.1:{port}")
    print(f"Administrative URL path: {ui_path}")
    print("Credentials and generated secrets were written to a root-managed environment file.")
    if web_choice == "automatic":
        print(f"HTTPS URL: https://{access_host}{ui_path}")
        print("A dedicated installer-owned HTTPS virtual host was created in its own Nginx configuration file.")
        print("Existing Nginx virtual hosts and configuration files were not modified.")
    else:
        print("Web-server configuration: skipped.")
        print("The application is installed and running on loopback only; it is not publicly reachable yet.")
        print(f"Planned URL after manual integration: https://{access_host}{ui_path}")
        _manual_proxy_instructions(port, ui_path)


def _installation_present() -> bool:
    return any(path.exists() or path.is_symlink() for path in
               (INSTALL_DIR, STATE_DIR, CONFIG_DIR, UNIT_FILE, STATE_FILE, ENV_FILE))


def _ask_action() -> str:
    while True:
        print("\nMihomo Subscription Generator — Installation Manager")
        print("  1) Install")
        print("  2) Remove")
        print("  3) Reinstall")
        print("  0) Exit")
        choice = input("Select an action [0-3]: ").strip().lower()
        if choice == "1":
            return "install"
        if choice == "2":
            return "remove"
        if choice == "3":
            return "reinstall"
        if choice in {"0", "q", "quit", "exit"}:
            return "exit"
        print("Invalid choice. Enter 0, 1, 2, or 3.")


def _ask_reinstall_mode() -> str:
    while True:
        print("\nReinstallation mode:")
        print("  1) Reinstall while preserving data")
        print("  2) Clean reinstall")
        print("  0) Back")
        choice = input("Select a mode [0-2]: ").strip().lower()
        if choice == "1":
            return "preserve"
        if choice == "2":
            return "clean"
        if choice in {"0", "q", "back"}:
            return "back"
        print("Invalid choice. Enter 0, 1, or 2.")


def _ask_removal_mode() -> str:
    while True:
        print("\nRemoval mode:")
        print("  1) Full removal — application, configuration, database, and generated files")
        print("  2) Remove while preserving data — remove the application, keep configuration and data")
        print("  0) Back")
        choice = input("Select a mode [0-2]: ").strip().lower()
        if choice == "1":
            return "full"
        if choice == "2":
            return "preserve"
        if choice in {"0", "q", "back"}:
            return "back"
        print("Invalid choice. Enter 0, 1, or 2.")


def _validate_managed_unit(state: InstallState) -> None:
    if UNIT_FILE.is_symlink() or not UNIT_FILE.is_file():
        raise RuntimeError("systemd unit is missing or unsafe; refusing lifecycle operation")
    expected = render_service(state.internal_port, state.ui_path.rstrip("/"))
    legacy = expected.replace(f" --root-path {state.ui_path.rstrip('/')}", "")
    if UNIT_FILE.read_text(encoding="utf-8") not in {expected, legacy}:
        raise RuntimeError("systemd unit differs from the installer-managed version; refusing to overwrite manual changes")


def _validate_lifecycle_paths() -> InstallState:
    account = pwd.getpwnam(SERVICE_USER)
    for directory in (INSTALL_DIR, STATE_DIR, CONFIG_DIR):
        if directory.is_symlink() or not directory.is_dir():
            raise RuntimeError(f"Installation directory is missing or unsafe: {directory}")
    if INSTALL_DIR.stat().st_uid != 0 or CONFIG_DIR.stat().st_uid != 0:
        raise RuntimeError("Application or configuration directory ownership changed")
    if STATE_DIR.stat().st_uid != account.pw_uid:
        raise RuntimeError("Persistent data directory ownership changed")
    for path, mode in ((STATE_FILE, 0o600), (ENV_FILE, 0o640)):
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f"Installation file is missing or unsafe: {path}")
        info = path.stat()
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) != mode:
            raise RuntimeError(f"Installation file ownership or permissions changed: {path}")
    if UNIT_FILE.is_symlink():
        raise RuntimeError("systemd unit is a symlink; refusing lifecycle operation")
    if UNIT_FILE.exists():
        info = UNIT_FILE.stat()
        if not UNIT_FILE.is_file() or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o644:
            raise RuntimeError("systemd unit ownership or permissions changed; refusing lifecycle operation")
    return load_state(STATE_FILE)


def _create_lifecycle_backup(label: str, paths: list[Path]) -> Path:
    root = Path("/var/backups/mihomo-sub-generator")
    if root.is_symlink():
        raise RuntimeError("Lifecycle backup directory must not be a symlink")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not root.is_dir() or root.stat().st_uid != 0:
        raise RuntimeError("Lifecycle backup directory is unsafe")
    os.chmod(root, 0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup_root = root / f"{label}-{stamp}-{secrets.token_hex(4)}"
    backup_root.mkdir(mode=0o700)
    try:
        for path in paths:
            if not (path.exists() or path.is_symlink()):
                continue
            if path.is_symlink():
                raise RuntimeError(f"Refusing to back up a symlink: {path}")
            destination = backup_root / path.as_posix().lstrip("/")
            destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if path.is_dir():
                shutil.copytree(path, destination, symlinks=True)
            else:
                shutil.copy2(path, destination)
        os.chmod(backup_root, 0o700)
    except Exception:
        shutil.rmtree(backup_root, ignore_errors=True)
        raise
    return backup_root


def _check_local_health(port: int) -> None:
    url = f"http://127.0.0.1:{port}/health"
    for attempt in range(10):
        try:
            with urllib.request.urlopen(url, timeout=3) as response:
                if response.status == 200:
                    return
        except (OSError, urllib.error.URLError):
            if attempt == 9:
                break
            time.sleep(1)
    raise RuntimeError("Local application health check failed")


def _fresh_environment(username: str, password: str, port: int, ui_path: str) -> dict[str, str]:
    return {
        "APP_SESSION_SECRET": secrets.token_urlsafe(48),
        "APP_CSRF_SECRET": secrets.token_urlsafe(48),
        "APP_ENCRYPTION_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"),
        "APP_INTERNAL_SUBSCRIPTION_SECRET": secrets.token_urlsafe(48),
        "APP_ADMIN_USERNAME": validate_admin_username(username),
        "APP_ADMIN_PASSWORD": validate_admin_password(password),
        "APP_BASE_PATH": ui_path.rstrip("/"),
        "APP_COOKIE_SECURE": "true",
        "PYTHONDONTWRITEBYTECODE": "1",
        "APP_DATABASE_PATH": str(STATE_DIR / "app.sqlite3"),
        "APP_OUTPUT_DIR": str(STATE_DIR / "generated"),
        "APP_TEMPLATE_PATH": str(INSTALL_DIR / "templates" / "by_Lavrenov.yaml"),
        "APP_PUBLIC_SUBSCRIPTION_INTERVAL": "3600",
    }


def _set_root_owned_tree(path: Path) -> None:
    """Apply the read-only ownership and permissions used for shipped app files."""
    os.chown(path, 0, 0)
    os.chmod(path, 0o755)
    for child in path.rglob("*"):
        if child.is_symlink():
            raise RuntimeError(f"Refusing a symlink in the application source tree: {child}")
        os.chown(child, 0, 0)
        os.chmod(child, 0o755 if child.is_dir() else 0o644)


def _copy_application_source(source_dir: Path, *, replace_templates: bool) -> None:
    """Deploy the same application payload for first install and both reinstall modes.

    Persistent state, environment secrets, and service metadata are deliberately
    managed by the caller; this operation only replaces shipped application files.
    """
    app_dir = INSTALL_DIR / "app"
    if app_dir.exists():
        shutil.rmtree(app_dir)
    shutil.copytree(source_dir / "app", app_dir, ignore=IGNORED_SOURCE)
    _set_root_owned_tree(app_dir)

    templates_dir = INSTALL_DIR / "templates"
    if replace_templates:
        if templates_dir.exists():
            shutil.rmtree(templates_dir)
        shutil.copytree(source_dir / "templates", templates_dir, ignore=IGNORED_SOURCE)
        _set_root_owned_tree(templates_dir)

    requirements = INSTALL_DIR / "requirements.txt"
    shutil.copy2(source_dir / "requirements.txt", requirements)
    os.chown(requirements, 0, 0)
    os.chmod(requirements, 0o644)


def _activate_and_check_service(port: int) -> None:
    """Use one service activation and health-check path for install and reinstall."""
    _run([SYSTEMCTL, "daemon-reload"])
    try:
        _run([SYSTEMCTL, "enable", "--now", f"{SERVICE_NAME}.service"], timeout=60)
        _run([SYSTEMCTL, "is-active", "--quiet", f"{SERVICE_NAME}.service"], timeout=15)
    except subprocess.CalledProcessError as exc:
        _print_service_start_diagnostics()
        raise RuntimeError(
            f"systemd did not activate {SERVICE_NAME}.service; diagnostics are shown above"
        ) from exc
    _check_local_health(port)


def _remove_runtime_payload() -> None:
    """Remove only replaceable runtime files, retaining templates and persistent data."""
    for managed_file in (INSTALL_DIR / "app", INSTALL_DIR / ".venv", INSTALL_DIR / "requirements.txt"):
        if managed_file.is_symlink():
            raise RuntimeError(f"Refusing to remove a symlinked runtime path: {managed_file}")
        if managed_file.is_dir():
            shutil.rmtree(managed_file)
        else:
            managed_file.unlink(missing_ok=True)


def _reset_persistent_data(uid: int, gid: int) -> None:
    for child in STATE_DIR.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    generated = STATE_DIR / "generated"
    generated.mkdir(mode=0o700)
    os.chown(STATE_DIR, uid, gid)
    os.chmod(STATE_DIR, 0o750)
    os.chown(generated, uid, gid)
    os.chmod(generated, 0o700)


def _restore_lifecycle_tree(source: Path, target: Path, uid: int, gid: int) -> None:
    restore_tree(source, target, replace_existing=True)
    if target == STATE_DIR and target.exists():
        os.chown(target, uid, gid)
        os.chmod(target, 0o750)
        for child in target.rglob("*"):
            os.chown(child, uid, gid, follow_symlinks=False)
        generated = target / "generated"
        if generated.exists() and not generated.is_symlink():
            os.chown(generated, uid, gid)
            os.chmod(generated, 0o700)
    elif target == CONFIG_DIR and target.exists():
        os.chown(target, 0, gid)
        os.chmod(target, 0o750)
        if ENV_FILE.exists():
            os.chown(ENV_FILE, 0, gid)
            os.chmod(ENV_FILE, 0o640)
        if STATE_FILE.exists():
            os.chown(STATE_FILE, 0, 0)
            os.chmod(STATE_FILE, 0o600)
    elif target == INSTALL_DIR and target.exists():
        os.chown(target, 0, 0)
        os.chmod(target, 0o755)


def reinstall(
    source_dir: Path, *, preserve_data: bool,
    username: str | None = None, password: str | None = None,
    access_mode: str | None = None, access_host: str | None = None,
) -> None:
    """Rebuild the runtime with a fresh port/path; optionally reset application data."""
    state = _validate_lifecycle_paths()
    if UNIT_FILE.exists():
        _validate_managed_unit(state)
    elif (INSTALL_DIR / "app").exists() or (INSTALL_DIR / ".venv").exists():
        raise RuntimeError("The systemd unit is missing while application files remain; refusing an unsafe repair")
    if bool(state.nginx_server_file) != bool(state.nginx_include_file):
        raise RuntimeError("Incomplete Nginx integration metadata; refusing reinstallation")
    source_dir = _validate_source_tree(source_dir)
    try:
        account = pwd.getpwnam(SERVICE_USER)
        group = grp.getgrnam(SERVICE_GROUP)
    except KeyError as exc:
        raise RuntimeError("The saved service account or group is missing; refusing automatic repair") from exc
    if account.pw_gid != group.gr_gid or account.pw_uid != STATE_DIR.stat().st_uid:
        raise RuntimeError("Service account/group ownership mismatch; refusing reinstallation")
    if access_mode is None and access_host is None:
        if preserve_data:
            access_mode, access_host = state.access_mode, state.access_host
        else:
            raise RuntimeError("Clean reinstall requires an explicit IP address or domain name")
    elif access_mode not in {"ip", "domain"} or not access_host:
        raise RuntimeError("Reinstall requires both an access mode and target")
    if access_mode == "domain":
        access_host = validate_domain(access_host)
    else:
        access_host = validate_ipv4(access_host)
    target = check_target(
        access_host if access_mode == "domain" else None,
        access_host if access_mode == "ip" else None,
    )
    if target is None or not target.ok:
        raise RuntimeError(target.detail if target else "Invalid access target")

    if not preserve_data:
        if username is None or password is None:
            raise RuntimeError("Clean reinstall requires new administrative credentials")
        username = validate_admin_username(username)
        password = validate_admin_password(password)

    had_unit = UNIT_FILE.is_file()
    old_route = bool(state.nginx_server_file and state.nginx_include_file)
    old_vhost = bool(state.nginx_config_file and state.nginx_enabled_file)
    if old_route and not Path(NGINX).is_file():
        _ensure_nginx_for_automatic_setup()
        raise RuntimeError(
            "Nginx was installed, but reinstallation was stopped before changing the application. "
            "Verify the Nginx package and service, then run Reinstall again."
        )
    old_port, old_path = state.internal_port, state.ui_path
    new_port, new_path = choose_loopback_port(), generate_ui_path()
    same_nginx_target = (
        access_mode == state.access_mode and access_host == state.access_host
    )
    updated_state = replace(
        state,
        access_mode=access_mode,
        access_host=access_host,
        internal_port=new_port,
        ui_path=new_path,
        nginx_server_file=state.nginx_server_file if same_nginx_target else None,
        nginx_include_file=state.nginx_include_file if same_nginx_target else None,
        nginx_config_file=state.nginx_config_file if same_nginx_target else None,
        nginx_enabled_file=state.nginx_enabled_file if same_nginx_target else None,
        nginx_certificate_file=state.nginx_certificate_file if same_nginx_target else None,
        nginx_key_file=state.nginx_key_file if same_nginx_target else None,
        nginx_certificate_source=state.nginx_certificate_source if same_nginx_target else None,
        certbot_certificate_name=state.certbot_certificate_name if same_nginx_target else None,
        standard_subscription_path=state.standard_subscription_path if preserve_data else None,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    if had_unit:
        _run([SYSTEMCTL, "stop", f"{SERVICE_NAME}.service"], timeout=45)

    backup_paths = [INSTALL_DIR, STATE_DIR, CONFIG_DIR, UNIT_FILE]
    if state.nginx_server_file:
        backup_paths.extend([Path(state.nginx_server_file), Path("/etc/nginx/mihomo-sub-generator")])
    try:
        backup_root = _create_lifecycle_backup("reinstall", backup_paths)
    except Exception as backup_exc:
        if had_unit:
            try:
                _run([SYSTEMCTL, "start", f"{SERVICE_NAME}.service"], timeout=45)
            except Exception as restart_exc:
                raise RuntimeError(
                    f"Could not create the pre-reinstall backup ({backup_exc}); service restart also failed ({restart_exc})"
                ) from restart_exc
        raise
    backup_install = backup_root / INSTALL_DIR.as_posix().lstrip("/")
    backup_state = backup_root / STATE_DIR.as_posix().lstrip("/")
    backup_config = backup_root / CONFIG_DIR.as_posix().lstrip("/")
    backup_unit = backup_root / UNIT_FILE.as_posix().lstrip("/")
    route_updated = False
    old_route_removed = False
    vhost_created = False
    vhost_updated = False

    try:
        _remove_runtime_payload()
        _copy_application_source(source_dir, replace_templates=not preserve_data)
        _create_venv_and_install_requirements()
        _validate_service_entrypoint()

        if preserve_data:
            env_text = ENV_FILE.read_text(encoding="utf-8")
            assignment = re.compile(r"(?m)^APP_BASE_PATH=.*$")
            if len(assignment.findall(env_text)) != 1:
                raise RuntimeError("The saved environment file has no unique APP_BASE_PATH; refusing to rewrite it")
            env_text = assignment.sub(
                render_environment({"APP_BASE_PATH": new_path.rstrip("/")}).rstrip("\n"), env_text
            )
            atomic_write_text(ENV_FILE, env_text, 0o640, uid=0, gid=account.pw_gid)
        else:
            _reset_persistent_data(account.pw_uid, account.pw_gid)
            atomic_write_text(
                ENV_FILE, render_environment(_fresh_environment(username, password, new_port, new_path)),
                0o640, uid=0, gid=account.pw_gid,
            )

        save_state(STATE_FILE, updated_state)
        atomic_write_text(UNIT_FILE, render_service(new_port, new_path.rstrip("/")), 0o644, uid=0, gid=0)
        _activate_and_check_service(new_port)

        if old_vhost:
            # Synchronize the dedicated vhost with the freshly generated port/path.
            # Reuse the saved certificate for the same target; ask for new paths otherwise.
            if same_nginx_target:
                certificate, certificate_key = state.nginx_certificate_file, state.nginx_key_file
                if state.nginx_certificate_source == "letsencrypt":
                    active, timer = renewal_timer_status()
                    if not active:
                        raise RuntimeError(f"Let's Encrypt renewal timer is not active ({timer})")
                    if state.certbot_certificate_name:
                        renew_certificate(state.certbot_certificate_name)
            else:
                certificate, certificate_key = _ask_tls_certificate_paths(access_mode, access_host)
            config_file, enabled_file = _configure_automatic_nginx_route(
                access_mode, access_host, new_port, new_path,
                certificate, certificate_key, previous=state.to_dict(),
            )
            vhost_updated = True
            updated_state = replace(
                updated_state, nginx_config_file=config_file, nginx_enabled_file=enabled_file,
                nginx_certificate_file=certificate, nginx_key_file=certificate_key,
                **_tls_state_fields(certificate, access_mode, access_host),
            )
            save_state(STATE_FILE, updated_state)
        elif old_route and same_nginx_target:
            # Backward compatibility for the previous include-based manager.
            update_nginx_route(
                state.nginx_server_file, state.nginx_include_file,
                old_port, old_path, new_port, new_path, access_host,
            )
            route_updated = True
        elif old_route:
            # Migrate a legacy include-based route to the dedicated vhost format.
            # The old route is removed only after its exact ownership checks pass;
            # rollback restores it if creation of the new standalone vhost fails.
            rollback_nginx_route(
                state.nginx_server_file, state.nginx_include_file, old_port, old_path
            )
            old_route_removed = True
            try:
                certificate, certificate_key = _ask_tls_certificate_paths(access_mode, access_host)
                route = _configure_automatic_nginx_route(
                    access_mode, access_host, new_port, new_path, certificate, certificate_key
                )
                server_file, include_file = route
                vhost_created = True
                updated_state = replace(
                    updated_state, nginx_config_file=server_file, nginx_enabled_file=include_file,
                    nginx_certificate_file=certificate, nginx_key_file=certificate_key,
                    **_tls_state_fields(certificate, access_mode, access_host),
                )
                save_state(STATE_FILE, updated_state)
            except Exception as exc:
                print(f"Automatic Nginx reconfiguration was not applied: {exc}")
                print("Reinstallation will be rolled back so the previous managed Nginx route remains available.")
                raise RuntimeError("Reinstallation cancelled because the managed Nginx route could not be moved safely") from exc
        else:
            # No installer-owned route is recorded. Do not infer ownership from
            # an installed Nginx package or edit an unrelated virtual host.
            web_choice = _ask_web_setup()
            if web_choice == "automatic":
                try:
                    certificate, certificate_key = _ask_tls_certificate_paths(access_mode, access_host)
                    route = _configure_automatic_nginx_route(
                        access_mode, access_host, new_port, new_path, certificate, certificate_key
                    )
                    server_file, include_file = route
                    vhost_created = True
                    updated_state = replace(
                        updated_state, nginx_config_file=server_file, nginx_enabled_file=include_file,
                        nginx_certificate_file=certificate, nginx_key_file=certificate_key,
                        **_tls_state_fields(certificate, access_mode, access_host),
                    )
                    save_state(STATE_FILE, updated_state)
                except Exception as exc:
                    print(f"Automatic Nginx integration was not applied: {exc}")
                    print("The application can remain installed on loopback without public access.")
                    fallback = input("Continue without public web access? [Y/n] (Enter = yes): ").strip().lower()
                    if fallback in {"n", "no", "cancel"}:
                        raise RuntimeError("Reinstallation cancelled after automatic web integration failed") from exc
            elif web_choice == "cancel":
                raise RuntimeError("Reinstallation cancelled by user during web setup")

    except Exception as exc:
        try:
            subprocess.run([SYSTEMCTL, "stop", f"{SERVICE_NAME}.service"],
                           check=False, capture_output=True, timeout=30)
            if vhost_created:
                remove_nginx_vhost(updated_state.to_dict())
            for target, saved in (
                (INSTALL_DIR, backup_install), (STATE_DIR, backup_state), (CONFIG_DIR, backup_config)
            ):
                _restore_lifecycle_tree(saved, target, account.pw_uid, account.pw_gid)
            if had_unit and backup_unit.exists():
                shutil.copy2(backup_unit, UNIT_FILE)
                os.chown(UNIT_FILE, 0, 0)
                os.chmod(UNIT_FILE, 0o644)
            elif not had_unit:
                UNIT_FILE.unlink(missing_ok=True)
            _run([SYSTEMCTL, "daemon-reload"])
            if route_updated:
                update_nginx_route(
                    state.nginx_server_file, state.nginx_include_file,
                    new_port, new_path, old_port, old_path, state.access_host,
                    check_public_health=False,
                )
            if vhost_updated:
                apply_nginx_vhost(
                    state.access_mode, state.access_host, old_port, old_path,
                    state.nginx_certificate_file, state.nginx_key_file,
                    previous=updated_state.to_dict(), check_public_health=False,
                    certificate_source=state.nginx_certificate_source or "existing",
                )
            if had_unit:
                _run([SYSTEMCTL, "start", f"{SERVICE_NAME}.service"], timeout=45)
                _check_local_health(old_port)
            if old_route_removed:
                # The snapshot restored the previous managed backup file; create a fresh
                # backup from the now-restored original server configuration.
                BACKUP_FILE.unlink(missing_ok=True)
                restored_server, restored_include = configure_nginx_route(
                    state.access_mode, state.access_host, old_port, old_path
                )
                original_state = load_state(STATE_FILE)
                save_state(
                    STATE_FILE,
                    replace(original_state, nginx_server_file=restored_server,
                            nginx_include_file=restored_include),
                )
        except Exception as rollback_exc:
            raise RuntimeError(f"Reinstallation failed ({exc}); rollback also failed ({rollback_exc})") from rollback_exc
        raise RuntimeError(
            f"Reinstallation failed; the previous application, data and service configuration were restored: {exc}"
        ) from exc

    print(f"Protected pre-reinstall backup: {backup_root}")
    if preserve_data:
        print("Reinstallation completed with application data preserved.")
        print("Database, generated files, administrator credentials, application secrets and local templates were retained.")
    else:
        print("Clean reinstallation completed.")
        print("Database, generated files, local templates, credentials and application secrets were reset.")
    print(f"New internal listener: 127.0.0.1:{new_port}")
    print(f"New administrative URL path: {new_path}")
    if route_updated or vhost_updated or vhost_created:
        print(f"Administrative URL: https://{access_host}{new_path}")
        print("The standalone managed Nginx configuration now uses the new port and secret URL path.")
    else:
        print("No managed Nginx route is configured. The application is available on loopback only.")
        print(f"Planned URL after manual integration: https://{access_host}{new_path}")
        _manual_proxy_instructions(new_port, new_path)


def uninstall(preserve_data: bool) -> None:
    """Remove verified installer files, optionally retaining persistent state."""
    state = _validate_lifecycle_paths()
    original_state = state
    if UNIT_FILE.is_symlink():
        raise RuntimeError("systemd unit is a symlink; refusing removal")
    unit_exists = UNIT_FILE.is_file()
    if unit_exists:
        _validate_managed_unit(state)
    elif (INSTALL_DIR / "app").exists() or (INSTALL_DIR / ".venv").exists():
        raise RuntimeError("Application files remain but the systemd unit is missing; refusing removal")
    account = pwd.getpwnam(SERVICE_USER)
    group = grp.getgrnam(SERVICE_GROUP)
    if account.pw_gid != group.gr_gid:
        raise RuntimeError("Service account/group mismatch; refusing removal")

    backup_paths = [INSTALL_DIR, STATE_DIR, CONFIG_DIR, UNIT_FILE]
    if state.nginx_server_file:
        backup_paths.extend([Path(state.nginx_server_file), Path("/etc/nginx/mihomo-sub-generator")])
    backup_root = _create_lifecycle_backup("uninstall", backup_paths)
    nginx_removed = False
    try:
        if unit_exists:
            _run([SYSTEMCTL, "stop", f"{SERVICE_NAME}.service"], timeout=60)
        if state.nginx_config_file or state.nginx_enabled_file:
            if not state.nginx_config_file or not state.nginx_enabled_file:
                raise RuntimeError("Incomplete standalone Nginx integration metadata; refusing removal")
            remove_nginx_vhost(state.to_dict())
            nginx_removed = True
            if preserve_data:
                state = replace(state, nginx_config_file=None, nginx_enabled_file=None,
                                nginx_certificate_file=None, nginx_key_file=None,
                                nginx_certificate_source=None, certbot_certificate_name=None)
                save_state(STATE_FILE, state)
        if state.nginx_server_file or state.nginx_include_file:
            if not state.nginx_server_file or not state.nginx_include_file:
                raise RuntimeError("Incomplete Nginx integration metadata; refusing removal")
            rollback_nginx_route(state.nginx_server_file, state.nginx_include_file,
                                 state.internal_port, state.ui_path)
            nginx_removed = True
            if preserve_data:
                state = replace(state, nginx_server_file=None, nginx_include_file=None)
                save_state(STATE_FILE, state)
        if unit_exists:
            _run([SYSTEMCTL, "disable", f"{SERVICE_NAME}.service"], timeout=45)
            UNIT_FILE.unlink()
            _run([SYSTEMCTL, "daemon-reload"])
        if preserve_data:
            _remove_runtime_payload()
        elif INSTALL_DIR.exists():
            shutil.rmtree(INSTALL_DIR)
        if not preserve_data:
            if STATE_DIR.exists():
                shutil.rmtree(STATE_DIR)
            if CONFIG_DIR.exists():
                shutil.rmtree(CONFIG_DIR)
            _remove_service_account(
                strict_user_removal=True, warn_group_removal=True
            )
    except Exception as exc:
        try:
            for path in (INSTALL_DIR, STATE_DIR, CONFIG_DIR):
                saved = backup_root / path.as_posix().lstrip("/")
                if saved.exists() and (not path.exists() or path == INSTALL_DIR):
                    # Restore missing trees, or only missing runtime entries when
                    # preserve-data removal has retained the templates directory.
                    restore_tree(saved, path, replace_existing=False)
            saved_unit = backup_root / UNIT_FILE.as_posix().lstrip("/")
            if unit_exists and not UNIT_FILE.exists() and saved_unit.exists():
                shutil.copy2(saved_unit, UNIT_FILE)
            subprocess.run([SYSTEMCTL, "daemon-reload"], check=False, capture_output=True, timeout=30)
            if nginx_removed and original_state.nginx_config_file:
                apply_nginx_vhost(
                    original_state.access_mode, original_state.access_host,
                    original_state.internal_port, original_state.ui_path,
                    original_state.nginx_certificate_file, original_state.nginx_key_file,
                    certificate_source=original_state.nginx_certificate_source or "existing",
                )
                save_state(STATE_FILE, original_state)
            elif nginx_removed:
                restored_server, restored_include = configure_nginx_route(
                    state.access_mode, state.access_host, state.internal_port, state.ui_path)
                original_state = load_state(backup_root / STATE_FILE.as_posix().lstrip("/"))
                save_state(STATE_FILE, replace(original_state, nginx_server_file=restored_server,
                                               nginx_include_file=restored_include))
            if unit_exists and UNIT_FILE.exists():
                subprocess.run([SYSTEMCTL, "enable", "--now", f"{SERVICE_NAME}.service"],
                               check=False, capture_output=True, timeout=45)
        except Exception as rollback_exc:
            raise RuntimeError(f"Removal failed ({exc}); rollback also failed ({rollback_exc})") from exc
        raise RuntimeError(f"Removal failed; restoration was attempted: {exc}") from exc
    print(f"Protected pre-removal backup: {backup_root}")
    if preserve_data:
        print("Application and virtual environment removed. Configuration, database, generated files, templates, secrets and service account were preserved.")
        print("Use 'Reinstall' to restore the application.")
    else:
        print("Full removal completed. Application, service, account, configuration, database and generated files were removed.")

def main() -> int:
    parser = argparse.ArgumentParser(description="Mihomo Subscription Generator lifecycle installer")
    parser.add_argument("--apply", action="store_true", help="open the interactive install/remove/reinstall menu")
    parser.add_argument("--source-dir", type=Path, default=Path(__file__).resolve().parents[2],
                        help="repository checkout containing app/ and requirements.txt")
    args = parser.parse_args()
    if not args.apply:
        print("Read-only installation plan")
        print(f"Target code: {INSTALL_DIR}")
        print(f"Mutable data: {STATE_DIR}")
        print(f"Protected config: {CONFIG_DIR}")
        print(f"systemd unit: {UNIT_FILE}")
        print("No files, accounts, packages, services, or firewall rules will be changed in plan mode.")
        print("Use --apply to open the install/remove/reinstall menu.")
        return 0
    if os.geteuid() != 0:
        print("--apply must be run as root.", file=sys.stderr)
        return 2

    # Back from a submenu returns to this lifecycle menu without terminating
    # the installer or recursively invoking main().
    while True:
        action = _ask_action()
        if action == "exit":
            print("Exiting.")
            return 0
        present = _installation_present()

        if action == "install":
            if present:
                print("An existing installation was detected. Choose 'Reinstall' to select a data-preserving or clean reinstall.")
                continue
            print("\nA new installation will be performed.")
            if input("Continue? [y/N]: ").strip().lower() not in {"y", "yes"}:
                print("Cancelled.")
                return 0
            username, password = _ask_credentials()
            access_mode, access_host = _ask_access_target()
            try:
                install(args.source_dir, username, password, access_mode, access_host)
            except Exception as exc:
                print(f"Installation failed: {exc.__class__.__name__}: {exc}", file=sys.stderr)
                return 1
            return 0

        if action == "remove":
            if not present:
                print("No installation was detected.")
                continue
            mode = _ask_removal_mode()
            if mode == "back":
                continue
            warning = ("FULL REMOVAL, including the database and all data"
                       if mode == "full" else "application removal while PRESERVING data")
            print(f"\nWARNING: {warning}.")
            if input("Type REMOVE to confirm: ").strip() != "REMOVE":
                print("Removal cancelled.")
                return 0
            try:
                uninstall(preserve_data=(mode == "preserve"))
            except Exception as exc:
                print(f"Removal failed: {exc.__class__.__name__}: {exc}", file=sys.stderr)
                return 1
            return 0

        if action == "reinstall":
            if not present:
                print("No saved installation was detected. Choose 'Install' first.")
                continue
            mode = _ask_reinstall_mode()
            if mode == "back":
                continue
            if mode == "preserve":
                print("\nApplication code and virtual environment will be rebuilt.")
                print("Database, generated files, administrator credentials, secrets and local templates will be preserved.")
            else:
                print("\nA CLEAN REINSTALL will reset the database, generated files, local templates, credentials and application secrets.")
                print("You can keep the current public target or choose a new IP/domain. Reinstallation never issues or replaces TLS certificates.")
            print("A new internal port and secret administrative URL path will be generated.")
            print("Any verified installer-managed Nginx route will be updated or moved to the new target and generated values.")
            if mode == "clean":
                if input("Type CLEAN to confirm the destructive clean reinstall: ").strip() != "CLEAN":
                    print("Clean reinstallation cancelled.")
                    return 0
            elif input("Continue with reinstallation? [y/N]: ").strip().lower() not in {"y", "yes"}:
                print("Cancelled.")
                return 0
            username = password = None
            saved_state = _validate_lifecycle_paths()
            access_mode, access_host = _ask_access_target(
                current_mode=saved_state.access_mode,
                current_host=saved_state.access_host,
            )
            if mode == "clean":
                username, password = _ask_credentials()
            try:
                reinstall(
                    args.source_dir, preserve_data=(mode == "preserve"),
                    username=username, password=password,
                    access_mode=access_mode, access_host=access_host,
                )
            except Exception as exc:
                print(f"Reinstallation failed: {exc.__class__.__name__}: {exc}", file=sys.stderr)
                return 1
            return 0
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
