#!/usr/bin/env python3
"""Initial application deployment for Ubuntu 24.04 and Debian 12.

Default mode is a read-only plan. Pass --apply to make host changes.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import grp
import os
import platform
import pwd
import re
import secrets
import shutil
import socket
import subprocess
import sys
import venv
from datetime import datetime, timezone
from dataclasses import dataclass, replace
from pathlib import Path

from .commands import run_command
from . import deployment
from .settings import (
    APT_GET, APP_NAME, CONFIG_DIR, ENV_FILE, GROUPDEL, INSTALL_DIR,
    NGINX, SERVICE_GROUP, SERVICE_NAME, SERVICE_USER, STATE_DIR, STATE_FILE,
    SYSTEMCTL, UNIT_FILE, USERADD, USERDEL,
)
from .console import ask, ask_secret, success, warning, error
from .preflight import (
    check_target, check_domain_matches_ip, detect_public_ipv4,
    supported_architecture, supported_distribution, parse_os_release,
)
from .nginx_ip import configure_ip_tls, validate_ipv4
from .nginx_domain import configure_domain_tls, validate_domain
from .state import InstallState, save_state
from .nginx_config import NginxConfigManager
from .remove import remove_installation
from .reinstall import execute_partial_reinstall, resolve_reinstall_preflight
from .full_reinstall import execute_full_reinstall, resolve_full_reinstall_preflight
from .removal_executor import execute_application_removal
from .removal_plan import RemovalComponent, RemovalSelection
from .removal_validation import (
    format_removal_preview,
    validate_removal_selection,
)


USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,64}$")
def validate_admin_username(value: str) -> str:
    if not USERNAME_RE.fullmatch(value):
        raise ValueError("Username must be 3-64 characters: letters, digits, dot, underscore or hyphen")
    return value


def validate_admin_password(value: str) -> str:
    if len(value) < 6:
        raise ValueError("Password must contain at least 6 characters")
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


def render_service(port: int) -> str:
    return f"""[Unit]
Description=Mihomo Subscription Generator
After=network.target

[Service]
Type=simple
User={SERVICE_USER}
Group={SERVICE_GROUP}
WorkingDirectory={INSTALL_DIR}
EnvironmentFile={ENV_FILE}
ExecStart={INSTALL_DIR}/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port {port}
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


def _write_new_file(path: Path, content: str, mode: int, uid: int, gid: int) -> None:
    """Compatibility wrapper; file creation is implemented in deployment.py."""
    deployment.write_new_file(path, content, mode, uid, gid)


def _run(command: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess:
    return run_command(command, timeout=timeout)


def _install_log(message: str) -> None:
    """Emit an unbuffered installation-stage marker without printing secrets."""
    print(f"[INSTALL] {message}", flush=True)


def _preflight_for_apply() -> None:
    try:
        os_info = parse_os_release(Path("/etc/os-release").read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeError("Cannot read /etc/os-release") from exc
    if not supported_distribution(os_info):
        raise RuntimeError("Supported systems are Ubuntu 24.04 and Debian 12 only")
    if supported_architecture(platform.machine()) is None:
        raise RuntimeError("Supported architectures are amd64 and arm64 only")
    if sys.version_info < (3, 11):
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


def _ask_access_target() -> tuple[str, str]:
    """Choose and validate the public IP address or domain used for UI access."""
    while True:
        print("Administrative UI access mode:")
        print("  1) IP address")
        print("  2) Domain name")
        mode = ask("Choose access mode [1/2] (enter 1 or 2; no default): ").strip().casefold()

        if mode in {"2", "domain", "dns"}:
            host = ask("Public domain name (example: panel.example.com): ").strip()
            try:
                host = validate_domain(host)
            except ValueError as exc:
                error(f"Invalid domain: {exc}")
                continue
            result = check_target(host, None)
            if not result or not result.ok:
                error(f"Invalid domain: {result.detail if result else 'not provided'}")
                continue

            server_ip = detect_public_ipv4()
            if server_ip:
                match = check_domain_matches_ip(host, server_ip)
                if not match.ok:
                    warning(f"WARNING: {match.detail}")
                    answer = ask("Continue with this domain anyway? [y/N]: ").strip().casefold()
                    if answer not in {"y", "yes"}:
                        continue
                else:
                    print(f"Domain check passed: {match.detail}")
            else:
                warning("WARNING: Could not determine the VPS public IPv4; domain-to-server matching was skipped.")
            return "domain", host

        if mode not in {"1", "ip", "ip only"}:
            error("Invalid choice. Enter 1 for IP address or 2 for domain name.")
            continue

        suggested_ip = detect_public_ipv4()
        if suggested_ip:
            print(f"Detected VPS public IPv4: {suggested_ip}")
            host = ask(f"Public IPv4 address [{suggested_ip}]: ").strip() or suggested_ip
        else:
            print("Could not automatically determine the VPS public IPv4.")
            host = ask("Public IPv4 address (example: 203.0.113.10): ").strip()

        result = check_target(None, host)
        if result and result.ok:
            try:
                return "ip", validate_ipv4(host)
            except ValueError as exc:
                error(f"Invalid IP: {exc}")
                continue
        error(f"Invalid IP: {result.detail if result else 'not provided'}")

def _ask_credentials() -> tuple[str, str]:
    while True:
        try:
            username = validate_admin_username(ask("Administrative username: ").strip())
            password = validate_admin_password(ask_secret("Administrative password: "))
            confirmation = ask_secret("Repeat password: ")
            if not secrets.compare_digest(password, confirmation):
                raise ValueError("Passwords do not match")
            return username, password
        except ValueError as exc:
            error(f"Invalid credentials: {exc}")


def _create_account() -> tuple[int, int]:
    _run([USERADD, "--system", "--user-group", "--home-dir", str(STATE_DIR),
          "--no-create-home", "--shell", "/usr/sbin/nologin", SERVICE_USER])
    account = pwd.getpwnam(SERVICE_USER)
    return account.pw_uid, account.pw_gid


def _restore_nginx_if_newly_installed(nginx_existed_before: bool) -> None:
    """Undo service activation caused by installing Nginx on a previously clean host."""
    if nginx_existed_before or not Path(NGINX).is_file():
        return
    # APT's nginx post-install scripts may enable and start the service before
    # our topology checks run. Keep a failed first install from leaving it active.
    subprocess.run([SYSTEMCTL, "stop", "nginx"], check=False, text=True, timeout=30)
    subprocess.run([SYSTEMCTL, "disable", "nginx"], check=False, text=True, timeout=30)


def _ask_web_setup() -> str:
    """Choose automatic Nginx/HTTPS setup, or install the service without public access."""
    while True:
        print("\nExternal web access:")
        print("  1) Configure a dedicated Nginx HTTPS virtual host")
        print("  2) Skip web-server configuration (install service without public access)")
        print("  3) Cancel the installation")
        choice = ask("Choose [1/2/3] (Enter = 2): ").strip().casefold()
        if choice in {"1", "auto", "automatic"}:
            return "automatic"
        if choice in {"", "2", "skip"}:
            return "skip"
        if choice in {"3", "cancel", "q"}:
            return "cancel"
        error("Invalid choice. Enter 1, 2 or 3.")


def _manual_proxy_instructions(port: int, ui_path: str) -> None:
    """Print a ready-to-paste location pair for an existing HTTPS server block."""
    print("\nManual Nginx integration:")
    print("Paste these locations inside the existing HTTPS server block for the selected IP/domain.")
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
    print("Validate the configuration with nginx -t, then reload Nginx.")


def _ask_continue_without_public_access(exc: Exception) -> bool:
    """Confirm that a failed optional HTTPS setup should not abort app installation."""
    error(f"Automatic HTTPS/Nginx setup failed: {exc.__class__.__name__}: {exc}")
    warning("The application service is already running locally. No public web access is configured yet.")
    answer = ask(
        "Continue installation without public web access? [Y/n] (Enter = yes): "
    ).strip().casefold()
    return answer not in {"n", "no", "cancel"}


def _create_virtual_environment() -> None:
    """Compatibility wrapper for the reusable deployment operation."""
    deployment.create_virtual_environment(
        INSTALL_DIR, _run, env_builder=venv.EnvBuilder,
    )


def install(source_dir: Path, username: str, password: str, access_mode: str, access_host: str) -> None:
    """Perform a first install. Existing product paths are never overwritten."""
    if access_mode not in {"ip", "domain"}:
        raise RuntimeError("Access mode must be ip or domain")
    if access_mode == "domain":
        access_host = validate_domain(access_host)
    username = validate_admin_username(username)
    password = validate_admin_password(password)
    _install_log("Stage 1/10: validate installation prerequisites")
    _preflight_for_apply()
    source_dir = source_dir.resolve()
    if (not (source_dir / "app" / "main.py").is_file()
            or not (source_dir / "requirements.txt").is_file()
            or not (source_dir / "templates" / "by_Lavrenov.yaml").is_file()):
        raise RuntimeError("Source directory must contain app/main.py and requirements.txt")
    target = check_target(access_host if access_mode == "domain" else None,
                          access_host if access_mode == "ip" else None)
    if target is None or not target.ok:
        raise RuntimeError(target.detail if target else "Invalid access target")

    _install_log("Stage 2/10: prepare service settings")
    port = choose_loopback_port()
    ui_path = generate_ui_path()
    secrets_map = {
        "APP_SESSION_SECRET": secrets.token_urlsafe(48),
        "APP_CSRF_SECRET": secrets.token_urlsafe(48),
        "APP_ENCRYPTION_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"),
        "APP_INTERNAL_SUBSCRIPTION_SECRET": secrets.token_urlsafe(48),
    }
    environment = {
        **secrets_map,
        "APP_ADMIN_USERNAME": username,
        "APP_ADMIN_PASSWORD": password,
        "APP_BASE_PATH": ui_path.rstrip("/"),
        "APP_COOKIE_SECURE": "true",
        "PYTHONDONTWRITEBYTECODE": "1",
        "APP_DATABASE_PATH": str(STATE_DIR / "app.sqlite3"),
        "APP_OUTPUT_DIR": str(STATE_DIR / "generated"),
        "APP_TEMPLATE_PATH": str(INSTALL_DIR / "templates" / "by_Lavrenov.yaml"),
        "APP_PUBLIC_SUBSCRIPTION_INTERVAL": "3600",
    }
    state = InstallState(
        schema_version=1,
        access_mode=access_mode,
        access_host=access_host,
        internal_port=port,
        ui_path=ui_path,
        created_at=datetime.now(timezone.utc).isoformat(),
        nginx_default_site_disabled=False,
    )

    nginx_existed_before = Path(NGINX).is_file()
    created_account = False
    created_paths: list[Path] = []
    unit_installed = False
    current_stage = "install system packages"
    try:
        # python3-venv is not guaranteed to be present on minimal Ubuntu/Debian images.
        _install_log("Stage 3/10: update APT package indexes")
        _run([APT_GET, "update"], timeout=900)
        _install_log("Stage 4/10: install Python venv support")
        _run([APT_GET, "install", "-y", "python3-venv"], timeout=900)
        current_stage = "create service account"
        _install_log("Stage 5/10: create dedicated service account and directories")
        uid, gid = _create_account()
        created_account = True

        deployment.create_service_directories(
            INSTALL_DIR, STATE_DIR, CONFIG_DIR, uid, gid, created_paths,
        )

        current_stage = "copy application files"
        _install_log("Stage 6/10: copy application source and templates")
        deployment.copy_application(source_dir, INSTALL_DIR)

        current_stage = "create Python virtual environment and install dependencies"
        _install_log("Stage 7/10: create Python virtual environment and install dependencies")
        _create_virtual_environment()

        current_stage = "write protected application configuration"
        _install_log("Stage 8/10: write protected configuration and installation state")
        _write_new_file(ENV_FILE, render_environment(environment), 0o640, 0, gid)
        created_paths.append(ENV_FILE)
        save_state(STATE_FILE, state)
        created_paths.append(STATE_FILE)

        current_stage = "install and start systemd service"
        _install_log("Stage 9/10: install systemd unit and start application service")
        _write_new_file(UNIT_FILE, render_service(port), 0o644, 0, 0)
        created_paths.append(UNIT_FILE)
        unit_installed = True
        deployment.start_service(SYSTEMCTL, SERVICE_NAME, _run, _install_log)

        current_stage = "wait for local application health endpoint"
        deployment.wait_for_health(port, _install_log)

        current_stage = "choose optional public web access"
        _install_log("Choose automatic HTTPS/Nginx setup or skip public web access")
        web_choice = _ask_web_setup()
        if web_choice == "cancel":
            raise RuntimeError("Installation cancelled by user")

        if web_choice == "automatic":
            current_stage = "configure HTTPS certificate and Nginx"
            _install_log("Configure HTTPS certificate and Nginx virtual host")
            try:
                if access_mode == "ip":
                    nginx_config_file = configure_ip_tls(access_host, port, ui_path)
                else:
                    nginx_config_file = configure_domain_tls(access_host, port, ui_path)

                # Persist the exact Nginx file owned by this installation. Future
                # update/reinstall/remove operations use the same resource manager.
                if nginx_config_file is not None:
                    try:
                        state = replace(state, nginx_config_file=str(nginx_config_file))
                        save_state(STATE_FILE, state)
                    except Exception:
                        NginxConfigManager().remove(Path(nginx_config_file))
                        raise
            except Exception as exc:
                if not _ask_continue_without_public_access(exc):
                    raise RuntimeError(
                        "Installation cancelled after automatic HTTPS/Nginx setup failed"
                    ) from exc
                _restore_nginx_if_newly_installed(nginx_existed_before)
                web_choice = "skip"

        if web_choice == "skip":
            warning("Web-server configuration skipped; the application is available only on loopback.")
            print(f"Planned URL after manual integration: https://{access_host}{ui_path}")
            _manual_proxy_instructions(port, ui_path)
    except Exception:
        error(f"Installation stage failed: {current_stage}")
        _install_log("Rollback: stop/disable service and remove files created by this attempt")
        _restore_nginx_if_newly_installed(nginx_existed_before)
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
            subprocess.run(
                [USERDEL, SERVICE_USER],
                check=False, text=True, capture_output=True, timeout=30,
            )
            # userdel may already remove the private user group. Only try
            # groupdel if the group still exists, avoiding a misleading error.
            try:
                grp.getgrnam(SERVICE_GROUP)
            except KeyError:
                pass
            else:
                subprocess.run(
                    [GROUPDEL, SERVICE_GROUP],
                    check=False, text=True, capture_output=True, timeout=30,
                )
        raise

    _install_log("All installation stages completed")
    success("Installation core deployed successfully.")
    print(f"Service: {SERVICE_NAME}.service")
    print(f"Internal listener: 127.0.0.1:{port}")
    print(f"Administrative URL path: {ui_path}")
    print("Credentials and generated secrets were written to a root-managed environment file.")
    if web_choice == "automatic":
        print(f"HTTPS URL: https://{access_host}{ui_path}")
        if access_mode == "ip":
            print("Certificates issued here with Let's Encrypt use the installer's daily systemd renewal timer.")
            print("Reused certificates keep their existing renewal configuration; custom certificates must be renewed by the operator.")
            print("Ensure inbound TCP ports 80 and 443 are allowed by the VPS/provider firewall.")
        else:
            print("Certificates issued here with Let's Encrypt use the installer's daily systemd renewal timer.")
            print("Reused or custom certificates remain under their existing renewal process.")
            print("Ensure the domain DNS A/AAAA records point to this VPS and inbound TCP ports 80 and 443 are allowed.")
    else:
        print("Web-server configuration: skipped.")
        print("The application is installed and running on loopback only; it is not publicly reachable yet.")
        print(f"Planned URL after manual integration: https://{access_host}{ui_path}")



@dataclass(frozen=True)
class MenuItem:
    """One item in the reusable, arbitrarily nested text menu."""

    label: str
    action: str | None = None
    children: tuple["MenuItem", ...] = ()
    implemented: bool = True
    unavailable_message: str | None = None


MAIN_MENU: tuple[MenuItem, ...] = (
    MenuItem("Install", action="install"),
    MenuItem(
        "Reinstall",
        children=(
            MenuItem("Full reinstall (refresh complete managed stack; preserve data and TLS)", action="reinstall_full"),
            MenuItem("Partial reinstall (preserve data, config and certificates)", action="reinstall_partial"),
        ),
    ),
    MenuItem(
        "Remove",
        children=(
            MenuItem("Full removal", action="remove_full"),
            MenuItem("Partial removal", action="remove_partial"),
        ),
    ),
)


def _run_menu(title: str, items: tuple[MenuItem, ...]) -> str:
    """Navigate any menu depth and return the selected implemented action.

    The menu engine only handles presentation and navigation. It does not know
    what an action does; operation handlers remain in the caller.
    """
    stack: list[tuple[str, tuple[MenuItem, ...]]] = [(title, items)]

    while stack:
        current_title, current_items = stack[-1]
        print()
        print(current_title)
        for index, item in enumerate(current_items, start=1):
            suffix = " [not implemented]" if not item.implemented else ""
            print(f"  {index}) {item.label}{suffix}")
        if len(stack) > 1:
            print("  0) Back")
        print("  Q) Exit")

        choice = ask("Select an option: ").strip().casefold()
        if choice == "q":
            return "exit"
        if choice in {"quit", "exit"}:
            return "exit"
        if choice in {"0", "b", "back"}:
            if len(stack) == 1:
                error("Invalid choice. Enter one of the displayed numbers or q to exit.")
                continue
            stack.pop()
            continue

        try:
            selected_index = int(choice) - 1
        except ValueError:
            error("Invalid choice. Enter one of the displayed numbers.")
            continue
        if not 0 <= selected_index < len(current_items):
            error("Invalid choice. Enter one of the displayed numbers.")
            continue

        selected = current_items[selected_index]
        if selected.children:
            stack.append((selected.label, selected.children))
            continue
        if selected.action is None:
            error("This menu item has no action configured.")
            continue
        if not selected.implemented:
            warning(selected.unavailable_message or "This operation is not implemented yet.")
            continue
        return selected.action

    return "exit"


def _installation_present() -> bool:
    """Detect any existing installation artifacts and block unsafe first installs."""
    return any(
        path.exists() or path.is_symlink()
        for path in (INSTALL_DIR, STATE_DIR, CONFIG_DIR, UNIT_FILE, STATE_FILE, ENV_FILE)
    )


_PARTIAL_REMOVAL_OPTIONS = (
    (RemovalComponent.APPLICATION_FILES, "Application files and Python virtualenv"),
    (RemovalComponent.APPLICATION_SERVICE, "Application systemd service only"),
    (RemovalComponent.APPLICATION_DATA, "SQLite database and generated files"),
    (RemovalComponent.APPLICATION_CONFIG, "Application configuration and secrets (app.env)"),
    (RemovalComponent.NGINX_CONFIG, "Managed Nginx configuration only"),
    (RemovalComponent.LETS_ENCRYPT, "Let's Encrypt / Certbot infrastructure and local certificates"),
    (RemovalComponent.SYSTEM_ACCOUNT, "Application system user and private group (only when all managed resources are removed)"),
)


def _ask_partial_removal_selection() -> RemovalSelection | None:
    """Collect explicit Partial Remove choices; q cancels without changes."""
    print()
    print("Partial removal — select one or more components (comma-separated numbers):")
    for index, (_component, label) in enumerate(_PARTIAL_REMOVAL_OPTIONS, start=1):
        print(f"  {index}) {label}")
    print("Dependencies are resolved and shown in a preview before any changes.")
    print("Let's Encrypt removal requires selecting the managed Nginx configuration too.")
    print("System account removal requires all managed components and a clean ownership check.")

    while True:
        answer = ask("Components [e.g. 1,3] (q = cancel): ").strip().casefold()
        if answer in {"q", "quit", "cancel"}:
            warning("Partial removal cancelled.")
            return None
        try:
            tokens = [token.strip() for token in answer.split(",")]
            if not tokens or any(not token for token in tokens):
                raise ValueError
            indexes = [int(token) for token in tokens]
            if any(index < 1 or index > len(_PARTIAL_REMOVAL_OPTIONS) for index in indexes):
                raise ValueError
            selected = {
                _PARTIAL_REMOVAL_OPTIONS[index - 1][0]
                for index in indexes
            }
            if not selected:
                raise ValueError
            return RemovalSelection(frozenset(selected))
        except ValueError:
            error("Invalid selection. Enter comma-separated component numbers, or q to cancel.")


def _run_full_reinstall(source_dir: Path) -> None:
    """Refresh the full managed application stack while preserving persistent resources."""
    if not _installation_present():
        warning("No installation was detected; Full Reinstall requires an existing installation.")
        return

    try:
        validated = resolve_full_reinstall_preflight(source_dir)
    except Exception as exc:
        error(f"Full Reinstall preflight failed: {exc.__class__.__name__}: {exc}")
        return

    print()
    print("Full Reinstall plan:")
    print(f"  REPLACE: application code, templates, requirements and Python virtualenv in {INSTALL_DIR}")
    print(f"  RECREATE: application systemd unit; keep the existing listener port {validated.application.state.internal_port}")
    if validated.install_python_venv:
        print("  REPAIR: install python3-venv because the active system Python lacks ensurepip support")
    else:
        print("  KEEP: existing system Python/venv support; no APT package changes")
    if validated.managed_nginx_config:
        print(f"  VERIFY ONLY: managed Nginx config ({validated.managed_nginx_config}) with nginx -t")
    else:
        print("  KEEP: existing external/manual web access configuration; no Nginx changes")
    if validated.certbot_renewal_configured:
        print("  VERIFY/PRESERVE: existing Certbot renewal service, timer and local certificates")
    else:
        print("  PRESERVE: existing certificate paths and external certificate management; no Certbot setup")
    print("  PRESERVE: SQLite database and generated files")
    print("  PRESERVE: app.env, administrator credentials and all application secrets")
    print("  PRESERVE: install.json, access host, listener port and private UI path")
    print("  PRESERVE: system account/group, Certbot data, certificates, ACME paths and deploy hook")
    print("  PRESERVE: all Nginx configuration, firewall rules and unrelated system packages")
    print("Rollback copies of the old application, virtualenv and service unit remain until /health succeeds.")
    warning("The application service will be stopped during the operation.")
    warning("No credentials, secrets, certificates, domains, ports or UI paths will be regenerated.")
    if ask('Type "FULL REINSTALL" to confirm: ').strip() != "FULL REINSTALL":
        warning("Full Reinstall cancelled; no changes were made.")
        return

    try:
        result = execute_full_reinstall(validated)
    except Exception as exc:
        error(f"Full Reinstall failed: {exc.__class__.__name__}: {exc}")
        return

    success("Full Reinstall completed; the application health check passed.")
    if result.repaired:
        print("Repaired prerequisites:")
        for item in result.repaired:
            print(f"  - {item}")
    else:
        print("No system package repairs were necessary.")
    print("Preserved resources:")
    for item in result.preserved:
        print(f"  - {item}")
    for message in result.warnings:
        warning(message)


def _run_partial_reinstall(source_dir: Path) -> None:
    """Refresh application code and runtime while preserving persistent resources."""
    if not _installation_present():
        warning("No installation was detected; Partial Reinstall requires an existing installation.")
        return

    try:
        validated = resolve_reinstall_preflight(source_dir)
    except Exception as exc:
        error(f"Partial Reinstall preflight failed: {exc.__class__.__name__}: {exc}")
        return

    print()
    print("Partial Reinstall plan:")
    print(f"  REPLACE: application code and templates in {INSTALL_DIR}")
    print(f"  REPLACE: requirements.txt and Python virtualenv")
    print(f"  REPLACE: application systemd unit (listener port {validated.state.internal_port})")
    print("  PRESERVE: SQLite database and generated files")
    print("  PRESERVE: app.env, administrator credentials and application secrets")
    print("  PRESERVE: installer state, access URL and UI path")
    print("  PRESERVE: application system account/group")
    print("  PRESERVE: Certbot, local certificates, renewal units and Nginx configuration")
    print("  PRESERVE: firewall rules and system packages")
    print("The old code, virtualenv and service unit are retained for rollback until health check succeeds.")
    warning("The application service will be stopped during the reinstall and started afterward.")
    if ask('Type "REINSTALL" to confirm: ').strip() != "REINSTALL":
        warning("Partial Reinstall cancelled; no changes were made.")
        return

    try:
        result = execute_partial_reinstall(validated)
    except Exception as exc:
        error(f"Partial Reinstall failed: {exc.__class__.__name__}: {exc}")
        return

    success("Partial Reinstall completed; the application health check passed.")
    print("Preserved resources:")
    for item in result.preserved:
        print(f"  - {item}")
    for message in result.warnings:
        warning(message)


def _run_partial_removal() -> None:
    """Validate, preview and execute a user-confirmed Partial Remove plan."""
    if not _installation_present():
        warning("No installation was detected.")
        return

    selection = _ask_partial_removal_selection()
    if selection is None:
        return

    try:
        validated = validate_removal_selection(selection)
    except Exception as exc:
        error(f"Partial removal validation failed: {exc.__class__.__name__}: {exc}")
        return

    print()
    print(format_removal_preview(validated))
    warning("WARNING: selected resources will be permanently deleted.")
    if ask('Type "REMOVE SELECTED" to confirm: ').strip() != "REMOVE SELECTED":
        warning("Partial removal cancelled; no changes were made.")
        return

    report = execute_application_removal(validated)
    if report.removed_resources:
        success("Removed resources:")
        for resource in report.removed_resources:
            print(f"  - {resource}")
    if report.preserved_resources:
        print("Preserved components:")
        for component in report.preserved_resources:
            print(f"  - {component}")
    if report.warnings:
        warning("Partial removal completed with warnings:")
        for message in report.warnings:
            warning(f"  - {message}")
    if report.errors:
        error("Partial removal stopped after an error:")
        for message in report.errors:
            error(f"  - {message}")
    elif report.completed:
        success("Partial removal completed.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Mihomo Subscription Generator installer")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="open the interactive installation management menu",
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="repository checkout containing app/ and requirements.txt",
    )
    args = parser.parse_args()

    if not args.apply:
        print("Read-only installer plan")
        print("Available operations: Install, Full Reinstall, Partial Reinstall, Full Removal, Partial Removal")
        print(f"Application code: {INSTALL_DIR}")
        print(f"Mutable data: {STATE_DIR}")
        print(f"Protected config and local certificates: {CONFIG_DIR}")
        print(f"systemd unit: {UNIT_FILE}")
        print("No files, accounts, packages, services, or firewall rules will be changed in plan mode.")
        print("Run with --apply to open the interactive management menu.")
        return 0

    if os.geteuid() != 0:
        error("--apply must be run as root (for example, with sudo).")
        return 2

    while True:
        action = _run_menu("Mihomo Subscription Generator — Installation Manager", MAIN_MENU)

        if action == "exit":
            print("Exiting.")
            return 0

        if action == "install":
            if _installation_present():
                warning("An existing installation or leftover installation files were detected.")
                warning("Initial installation is blocked to avoid overwriting existing data.")
                continue

            print("This will create the application account, directories, Python venv and systemd service.")
            print("Nginx and Certbot are optional: automatic HTTPS setup may install them; you can also skip public web access.")
            print("It will not change firewall rules or 3x-ui settings. Certificate issuance requires inbound TCP 80; public HTTPS access requires TCP 443.")
            if ask("Continue with initial installation? [y/N] (enter y or n; Enter = n): ").strip().lower() not in {"y", "yes"}:
                warning("Installation cancelled.")
                continue

            username, password = _ask_credentials()
            access_mode, access_host = _ask_access_target()
            try:
                install(args.source_dir, username, password, access_mode, access_host)
            except Exception as exc:
                error(f"Installation failed: {exc.__class__.__name__}: {exc}")
            continue

        if action == "reinstall_full":
            _run_full_reinstall(args.source_dir)
            continue

        if action == "reinstall_partial":
            _run_partial_reinstall(args.source_dir)
            continue

        if action == "remove_partial":
            _run_partial_removal()
            continue

        if action == "remove_full":
            if not _installation_present():
                warning("No installation was detected.")
                continue

            print()
            warning("WARNING: this permanently removes the generator, its database and generated files,")
            warning("app.env secrets, local Let's Encrypt certificates, Certbot data, managed Nginx configuration,")
            warning("and the dedicated application system user/private group (if ownership checks pass).")
            print("The Nginx package, unrelated Nginx sites, firewall rules and system packages will be preserved.")
            if ask('Type "REMOVE" to confirm complete removal: ').strip() != "REMOVE":
                warning("Removal cancelled.")
                continue

            try:
                remove_installation()
            except Exception as exc:
                error(f"Removal failed: {exc.__class__.__name__}: {exc}")
            continue

        error(f"Unknown installer action: {action}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
