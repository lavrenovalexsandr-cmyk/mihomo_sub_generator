#!/usr/bin/env python3
"""Safe IPv4 HTTPS setup that preserves unrelated Nginx virtual hosts.

IP literals do not provide a usable TLS SNI value, so the certificate must be
served by the IPv4 default TLS server. Existing HTTPS listeners are therefore
a hard conflict; unrelated HTTP-only vhosts can remain enabled.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .commands import run_command
from . import nginx_common, settings
from .validation import validate_public_ipv4
from .nginx_config import NginxConfigManager
from .certificate_selection import choose_certificate
from .certificates import resolve_certificate
from .tls_manager import configure_tls as _configure_tls
from .nginx_common import LE_ARGS
from .settings import (
    APT_GET, CERTBOT_VENV, CURL, DEPLOY_HOOK, LE_CONFIG_DIR, LE_LOGS_DIR,
    LE_WORK_DIR, MANAGED_MARKER, NGINX, NGINX_CONFIG_DIR, OPENSSL,
    RENEW_SERVICE, RENEW_TIMER, SYSTEMCTL, WEBROOT, NGINX_IP_MANAGED_CONF,
)

MANAGED_CONF = NGINX_IP_MANAGED_CONF


def validate_ipv4(value: str) -> str:
    return validate_public_ipv4(value)


def render_deploy_hook() -> str:
    return nginx_common.render_deploy_hook()


def render_http_config(ip: str) -> str:
    ip = validate_ipv4(ip)
    return f"""{MANAGED_MARKER}
server {{
    listen 80;
    server_name {ip};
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
def render_https_config(
    ip: str,
    port: int,
    ui_path: str,
    *,
    certificate: Path | str | None = None,
    private_key: Path | str | None = None,
    acme_enabled: bool = True,
) -> str:
    ip = validate_ipv4(ip)
    nginx_common.validate_app_settings(port, ui_path)
    cert_dir = LE_CONFIG_DIR / "live" / ip
    certificate = nginx_common.nginx_path(certificate or (cert_dir / "fullchain.pem"))
    private_key = nginx_common.nginx_path(private_key or (cert_dir / "privkey.pem"))
    acme_location = f"""    location ^~ /.well-known/acme-challenge/ {{
        root {WEBROOT};
        default_type text/plain;
        try_files $uri =404;
    }}

""" if acme_enabled else ""
    return f"""{MANAGED_MARKER}
server {{
    listen 80;
    server_name {ip};
    access_log off;

{acme_location}    location / {{
        return 301 https://{ip}$request_uri;
    }}
}}

server {{
    listen 443 ssl default_server;
    server_name _;
    access_log off;

    ssl_certificate {certificate};
    ssl_certificate_key {private_key};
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


def _issue_ip_certificate(certbot: Path, certbot_args: list[str], ip: str) -> None:
    """Issue the selected IP certificate using staging or production ACME."""
    command = [*certbot_args, "--cert-name", ip]
    if settings.USE_LETSENCRYPT_STAGING:
        command.append("--staging")
    _run(command, timeout=900)


def _curl_tls_args() -> list[str]:
    """Allow the untrusted staging CA only for the installer's local HTTPS probe."""
    return ["--insecure"] if settings.USE_LETSENCRYPT_STAGING else []


def _nginx_dump() -> str:
    return nginx_common.nginx_dump(NGINX, _run)


def _check_fresh_nginx_topology(
    dump: str,
    *,
    conf_dir: Path = NGINX_CONFIG_DIR,
    managed_conf: Path | None = None,
    ip: str | None = None,
) -> None:
    """Check that IP TLS can be added without changing any existing vhost.

    IP literals do not send TLS SNI, so this config must own the default TLS
    certificate. Existing HTTPS listeners therefore cause a safe refusal.
    Existing HTTP-only sites are allowed and remain untouched.
    """
    if managed_conf is None:
        managed_conf = Path(conf_dir) / MANAGED_CONF.name
    include_line = f"include {conf_dir}/*.conf;"
    if include_line not in dump:
        raise RuntimeError(
            "Nginx does not include the expected conf.d directory; refusing to guess an insertion point"
        )
    if managed_conf.exists() or managed_conf.is_symlink():
        raise RuntimeError(f"Managed Nginx path already exists: {managed_conf}")

    uncommented = "\n".join(line.split("#", 1)[0] for line in dump.splitlines())
    active_tls_listeners = re.findall(
        r"(?<![A-Za-z0-9_])listen\s+[^;{}]*?\b443\b[^;{}]*;",
        uncommented,
    )
    if active_tls_listeners:
        raise RuntimeError(
            "An HTTPS listener already exists; IP mode cannot safely replace its no-SNI certificate"
        )

    if ip is not None:
        ip = validate_ipv4(ip)
        for directive in re.findall(
            r"(?<![A-Za-z0-9_])server_name\s+([^;]+);", uncommented
        ):
            if ip in {name.lower() for name in directive.split()}:
                raise RuntimeError(
                    f"Nginx already has a virtual host for {ip}; refusing to create a duplicate"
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


def configure_ip_tls(
    ip: str,
    port: int,
    ui_path: str,
    *,
    certificate_path: Path | str | None = None,
    private_key_path: Path | str | None = None,
) -> Path:
    """Configure IP HTTPS using the shared TLS lifecycle."""
    ip = validate_ipv4(ip)
    if (certificate_path is not None or private_key_path is not None):
        if certificate_path is None or private_key_path is None:
            raise ValueError("Both certificate_path and private_key_path must be provided")
        selected_certificate = resolve_certificate(
            "ip", ip,
            certificate_path, private_key_path,
        )
    else:
        selected_certificate = None

    def validate_issued_certificate(certificate: Path, host: str) -> None:
        san = _run([
            OPENSSL, "x509", "-in", str(certificate),
            "-noout", "-ext", "subjectAltName",
        ]).stdout
        if f"IP Address:{host}" not in san:
            raise RuntimeError(
                "Issued certificate does not contain the requested IP subjectAltName"
            )

    def build_certbot_args(certbot: Path) -> list[str]:
        return [
            str(certbot), *LE_ARGS, "certonly", "--non-interactive",
            "--agree-tos", "--register-unsafely-without-email",
            "--preferred-profile", "shortlived",
            "--webroot", "--webroot-path", str(WEBROOT),
            "--ip-address", ip, "--deploy-hook", str(DEPLOY_HOOK),
        ]

    def build_probe(use_letsencrypt: bool) -> list[str]:
        # IP TLS has no SNI; probe the default certificate without NAT loopback.
        tls_args = _curl_tls_args() if use_letsencrypt else ["--insecure"]
        return [
            CURL, *tls_args, "--noproxy", "*", "--fail", "--silent",
            "--show-error", "--output", "/dev/null", "--max-time", "15",
            "--connect-to", f"{ip}:443:127.0.0.1:443",
            f"https://{ip}{ui_path}login",
        ]

    return _configure_tls(
        host=ip, mode="ip",
        nginx_binary=NGINX, systemctl=SYSTEMCTL, apt_get=APT_GET,
        managed_conf=MANAGED_CONF,
        le_config_dir=LE_CONFIG_DIR, le_work_dir=LE_WORK_DIR,
        le_logs_dir=LE_LOGS_DIR, webroot=WEBROOT,
        deploy_hook=DEPLOY_HOOK, renew_service=RENEW_SERVICE,
        renew_timer=RENEW_TIMER, le_args=LE_ARGS, runner=_run,
        select_certificate=choose_certificate,
        selected_certificate=selected_certificate,
        check_topology=lambda: _check_fresh_nginx_topology(_nginx_dump(), ip=ip),
        render_http=lambda: render_http_config(ip),
        render_https=lambda **kwargs: render_https_config(
            ip, port, ui_path, **kwargs
        ),
        install_certbot=_install_certbot,
        build_certbot_args=build_certbot_args,
        issue_certificate=_issue_ip_certificate,
        validate_certificate=validate_issued_certificate,
        build_probe=build_probe,
        install_renewal=_install_renewal_units,
        render_deploy_hook=render_deploy_hook,
        config_manager=NginxConfigManager(),
    )
