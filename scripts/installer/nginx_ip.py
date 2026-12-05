#!/usr/bin/env python3
"""Conservative IPv4 HTTPS setup for a fresh Nginx installation.

This module deliberately refuses to take over an existing HTTPS topology. IP
literals do not provide a usable TLS SNI value, so the certificate must be
served by the IPv4 default TLS server.
"""
from __future__ import annotations

import ipaddress
import re
import shutil
import subprocess
from pathlib import Path

from .commands import run_command
from . import nginx_common
from .nginx_common import (
    APT_GET, CERTBOT_VENV, DEPLOY_HOOK, LE_CONFIG_DIR, LE_LOGS_DIR,
    LE_WORK_DIR, NGINX, RENEW_SERVICE, RENEW_TIMER, SYSTEMCTL, WEBROOT,
)

LE_ARGS = nginx_common.letsencrypt_args(LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR)
MANAGED_CONF = Path("/etc/nginx/conf.d/mihomo-sub-generator-ip.conf")
DEFAULT_LINK = Path("/etc/nginx/sites-enabled/default")
DEFAULT_TARGET = Path("/etc/nginx/sites-available/default")


def validate_ipv4(value: str) -> str:
    parsed = ipaddress.ip_address(value)
    if not isinstance(parsed, ipaddress.IPv4Address) or not parsed.is_global:
        raise ValueError("IP TLS mode currently requires a public global IPv4 address")
    return str(parsed)


def render_deploy_hook() -> str:
    return nginx_common.render_deploy_hook()


def render_http_config() -> str:
    return f"""# Managed by mihomo-sub-generator. Do not edit.
server {{
    listen 80 default_server;
    server_name _;
    access_log off;

    location ^~ /.well-known/acme-challenge/ {{
        root {WEBROOT};
        default_type text/plain;
        try_files $uri =404;
    }}

    location / {{
        return 404;
    }}
}}
"""


def render_https_config(ip: str, port: int, ui_path: str) -> str:
    ip = validate_ipv4(ip)
    nginx_common.validate_app_settings(port, ui_path)
    cert_dir = str(LE_CONFIG_DIR / "live" / ip)
    return f"""# Managed by mihomo-sub-generator. Do not edit.
server {{
    listen 80 default_server;
    server_name _;
    access_log off;

    location ^~ /.well-known/acme-challenge/ {{
        root {WEBROOT};
        default_type text/plain;
        try_files $uri =404;
    }}

    location / {{
        return 301 https://{ip}$request_uri;
    }}
}}

server {{
    listen 443 ssl default_server;
    server_name _;
    access_log off;

    ssl_certificate {cert_dir}/fullchain.pem;
    ssl_certificate_key {cert_dir}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 1d;

    location = {ui_path.rstrip("/")} {{
        return 301 https://{ip}{ui_path};
    }}

    location ^~ {ui_path} {{
        proxy_pass http://127.0.0.1:{port};
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_redirect off;
    }}

    location / {{
        return 404;
    }}
}}
"""


def _run(command: list[str], *, timeout: int = 300) -> subprocess.CompletedProcess:
    return nginx_common.run_checked(command, timeout=timeout, runner=run_command)


def _nginx_dump() -> str:
    return nginx_common.nginx_dump(NGINX, _run)


def _check_fresh_nginx_topology(
    dump: str,
    *,
    conf_dir: Path = Path("/etc/nginx/conf.d"),
    sites_enabled: Path = Path("/etc/nginx/sites-enabled"),
    default_link: Path = DEFAULT_LINK,
    default_target: Path = DEFAULT_TARGET,
    managed_conf: Path = MANAGED_CONF,
) -> None:
    """Allow only the distro stock default site; refuse all custom vhosts."""
    include_line = f"include {conf_dir}/*.conf;"
    if include_line not in dump:
        raise RuntimeError("Nginx does not include the expected conf.d directory; refusing to guess an insertion point")
    if managed_conf.exists() or managed_conf.is_symlink():
        raise RuntimeError(f"Managed Nginx path already exists: {managed_conf}")
    if any(path.is_file() for path in conf_dir.glob("*.conf")):
        raise RuntimeError("Custom Nginx conf.d files exist; refusing to change the default TLS server")
    enabled = list(sites_enabled.iterdir()) if sites_enabled.is_dir() else []
    if enabled:
        if enabled != [default_link] or not default_link.is_symlink():
            raise RuntimeError("Non-default Nginx sites are enabled; refusing to take over the default server")
        try:
            target = default_link.resolve(strict=True)
        except OSError as exc:
            raise RuntimeError("Cannot resolve the stock Nginx default-site symlink") from exc
        if target != default_target:
            raise RuntimeError("The enabled Nginx default site is not the distro stock site")

    # Strip comments before examining directives so examples never count.
    uncommented = "\n".join(line.split("#", 1)[0] for line in dump.splitlines())

    # An existing TLS listener means the no-SNI certificate selection is not
    # ours to change. Directives may share a line with a block opener.
    active_tls_listeners = re.findall(
        r"(?<![A-Za-z0-9_])listen\s+[^;{}]*?\b443\b[^;{}]*;",
        uncommented,
    )
    if active_tls_listeners:
        raise RuntimeError("An HTTPS listener already exists; IP mode cannot safely replace its no-SNI certificate")

    # Count every active server block in the fully expanded nginx -T output.
    # A fresh host has either the single enabled distro default vhost or none;
    # any additional block may be an HTTP-only/custom vhost from another include.
    active_server_blocks = re.findall(
        r"(?<![A-Za-z0-9_])server\s*\{",
        uncommented,
    )
    expected_server_blocks = 1 if enabled else 0
    if len(active_server_blocks) != expected_server_blocks:
        raise RuntimeError(
            "Unexpected Nginx server blocks exist outside the stock default site; refusing to replace listeners"
        )


def _write_atomic(path: Path, content: str, mode: int = 0o644) -> None:
    nginx_common.write_atomic(path, content, mode)


def _install_certbot() -> Path:
    return nginx_common.install_certbot(
        CERTBOT_VENV,
        runner=_run,
        package_spec="certbot>=5.4,<6",
        minimum_version=(5, 4),
        minimum_version_error="lacks IP webroot support; version 5.4 or newer is required",
    )


def _install_renewal_units(certbot: Path, created_files: list[Path]) -> None:
    nginx_common.install_renewal_units(
        certbot,
        created_files,
        le_args=LE_ARGS,
        service_path=RENEW_SERVICE,
        timer_path=RENEW_TIMER,
        systemctl=SYSTEMCTL,
        service_description="Renew Mihomo Subscription Generator IP TLS certificate",
        timer_description="Daily renewal check for Mihomo Subscription Generator IP TLS certificate",
        write_file=_write_atomic,
        runner=_run,
    )


def configure_ip_tls(ip: str, port: int, ui_path: str) -> None:
    """Configure HTTPS only when the Nginx host is demonstrably fresh.

    Nginx package installation is explicitly confirmed when it is absent.
    Existing custom Nginx sites or TLS listeners cause a safe refusal.
    """
    ip = validate_ipv4(ip)
    nginx_common.ensure_nginx_installed(NGINX, APT_GET, _run)

    if not Path(NGINX).is_file() or not Path(SYSTEMCTL).is_file():
        raise RuntimeError("Nginx or systemd is unavailable")
    # Inspect the complete configuration before changing the service state.
    # Do not start a pre-existing stopped Nginx instance just to discover that
    # its virtual-host topology is incompatible.
    dump = _nginx_dump()
    _check_fresh_nginx_topology(dump)

    nginx_was_active = subprocess.run(
        [SYSTEMCTL, "is-active", "--quiet", "nginx"], check=False
    ).returncode == 0
    nginx_was_enabled = subprocess.run(
        [SYSTEMCTL, "is-enabled", "--quiet", "nginx"], check=False
    ).returncode == 0

    removed_default = False
    created_directories: list[Path] = []
    created_files: list[Path] = []
    nginx_config_touched = False
    nginx_started_by_installer = False
    nginx_enabled_by_installer = False
    renewal_timer_enable_attempted = False
    certbot: Path | None = None
    try:
        nginx_common.ensure_paths_absent(
            (LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR, WEBROOT),
            "An existing Certbot certificate path would conflict",
        )
        if DEFAULT_LINK.is_symlink():
            answer = input(
                "The enabled Nginx default-site file will be disabled so the IP certificate "
                "can be served as the no-SNI default. Any local edits in that file "
                "will stop being active until it is re-enabled. Continue? "
                "[y/N] (enter y or n; Enter = n): "
            ).strip().lower()
            if answer not in {"y", "yes"}:
                raise RuntimeError("Disabling the stock Nginx default site was declined")
            DEFAULT_LINK.unlink()
            removed_default = True

        if WEBROOT.exists() or WEBROOT.is_symlink():
            raise RuntimeError(f"ACME webroot already exists; refusing to reuse it: {WEBROOT}")
        nginx_common.create_acme_directories(
            LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR, WEBROOT, created_directories
        )
        nginx_common.ensure_paths_absent(
            (DEPLOY_HOOK, RENEW_SERVICE, RENEW_TIMER),
            "Refusing to overwrite existing renewal path",
        )
        _write_atomic(MANAGED_CONF, render_http_config())
        created_files.append(MANAGED_CONF)
        nginx_config_touched = True
        _run([NGINX, "-t"])
        if nginx_was_active:
            _run([SYSTEMCTL, "reload", "nginx"])
        else:
            nginx_started_by_installer = True
            nginx_enabled_by_installer = not nginx_was_enabled
            _run([SYSTEMCTL, "enable", "--now", "nginx"])
        certbot = _install_certbot()
        _write_atomic(DEPLOY_HOOK, render_deploy_hook(), 0o750)
        created_files.append(DEPLOY_HOOK)
        certbot_args = [
            str(certbot), *LE_ARGS, "certonly", "--non-interactive",
            "--agree-tos", "--register-unsafely-without-email",
            "--preferred-profile", "shortlived",
            "--webroot", "--webroot-path", str(WEBROOT),
            "--ip-address", ip,
            "--deploy-hook", str(DEPLOY_HOOK),
        ]
        # Exercise HTTP-01 against staging under a separate certificate name,
        # then request the production certificate under the final IP name.
        _run([
            *certbot_args,
            "--cert-name", "mihomo-ip-staging",
            "--staging",
        ], timeout=900)
        _run([*certbot_args, "--cert-name", ip], timeout=900)
        _run(
            [str(certbot), *LE_ARGS, "delete", "--non-interactive", "--cert-name", "mihomo-ip-staging"],
            timeout=120,
        )
        cert = LE_CONFIG_DIR / "live" / ip / "fullchain.pem"
        key = LE_CONFIG_DIR / "live" / ip / "privkey.pem"
        if not cert.is_file() or not key.is_file():
            raise RuntimeError("Certbot did not create the expected IP certificate and key")
        san = _run(["/usr/bin/openssl", "x509", "-in", str(cert), "-noout", "-ext", "subjectAltName"]).stdout
        if f"IP Address:{ip}" not in san:
            raise RuntimeError("Issued certificate does not contain the requested IP subjectAltName")
        _write_atomic(MANAGED_CONF, render_https_config(ip, port, ui_path))
        _run([NGINX, "-t"])
        _run([SYSTEMCTL, "reload", "nginx"])
        # Verify the no-SNI IP certificate and the reverse-proxied login page
        # locally, without depending on external NAT loopback support.
        _run([
            "/usr/bin/curl", "--noproxy", "*", "--fail", "--silent",
            "--show-error", "--output", "/dev/null", "--max-time", "15",
            "--connect-to", f"{ip}:443:127.0.0.1:443",
            f"https://{ip}{ui_path}login",
        ], timeout=20)
        renewal_timer_enable_attempted = True
        _install_renewal_units(certbot, created_files)
    except Exception:
        if renewal_timer_enable_attempted:
            subprocess.run([SYSTEMCTL, "disable", "--now", RENEW_TIMER.name],
                           check=False, capture_output=True, text=True)
        if certbot is not None:
            for cert_name in (ip, "mihomo-ip-staging"):
                subprocess.run(
                    [str(certbot), *LE_ARGS, "delete", "--non-interactive", "--cert-name", cert_name],
                    check=False, capture_output=True, text=True, timeout=120,
                )
        for created_file in reversed(created_files):
            created_file.unlink(missing_ok=True)
        for directory in reversed(created_directories):
            shutil.rmtree(directory, ignore_errors=True)
        if removed_default and DEFAULT_TARGET.exists():
            DEFAULT_LINK.symlink_to(DEFAULT_TARGET)
        subprocess.run([SYSTEMCTL, "daemon-reload"], check=False, capture_output=True, text=True)
        if nginx_config_touched:
            restored_test = subprocess.run(
                [NGINX, "-t"], check=False, capture_output=True, text=True
            )
            if nginx_was_active and restored_test.returncode == 0:
                subprocess.run(
                    [SYSTEMCTL, "reload", "nginx"], check=False, capture_output=True, text=True
                )
            elif nginx_started_by_installer:
                subprocess.run(
                    [SYSTEMCTL, "stop", "nginx"], check=False, capture_output=True, text=True
                )
            if nginx_enabled_by_installer:
                subprocess.run(
                    [SYSTEMCTL, "disable", "nginx"], check=False, capture_output=True, text=True
                )
        raise
