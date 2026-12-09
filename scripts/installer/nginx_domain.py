#!/usr/bin/env python3
"""Domain-based HTTPS setup using an isolated Nginx vhost and Let's Encrypt."""
from __future__ import annotations

import re
import socket
import subprocess
from pathlib import Path

from .commands import run_command
from . import nginx_common, settings
from .validation import normalize_domain
from .nginx_config import NginxConfigManager
from .certificate_selection import choose_certificate
from .certificates import resolve_certificate
from .tls_manager import configure_tls as _configure_tls
from .nginx_common import LE_ARGS
from .settings import (
    APT_GET, CERTBOT_VENV, CURL, DEPLOY_HOOK, LE_CONFIG_DIR, LE_LOGS_DIR,
    LE_WORK_DIR, MANAGED_MARKER, NGINX, NGINX_CONFIG_DIR, OPENSSL,
    RENEW_SERVICE, RENEW_TIMER, SYSTEMCTL, WEBROOT, NGINX_DOMAIN_MANAGED_CONF,
)

MANAGED_CONF = NGINX_DOMAIN_MANAGED_CONF


def validate_domain(value: str) -> str:
    return normalize_domain(value)


def _validate_app(port: int, ui_path: str) -> None:
    nginx_common.validate_app_settings(port, ui_path)


def ipv6_available() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as listener:
            listener.bind(("::1", 0))
        return True
    except OSError:
        return False


def render_http_config(domain: str, *, ipv6: bool = False) -> str:
    domain = validate_domain(domain)
    ipv6_listen = "    listen [::]:80;\n" if ipv6 else ""
    return f"""{MANAGED_MARKER}
server {{
    listen 80;
{ipv6_listen}    server_name {domain};
    access_log off;

    location ^~ /.well-known/acme-challenge/ {{
        root {WEBROOT};
        default_type text/plain;
        try_files $uri =404;
    }}

    location / {{
        return 301 https://{domain}$request_uri;
    }}
}}
"""
def render_https_config(
    domain: str,
    port: int,
    ui_path: str,
    *,
    ipv6: bool = False,
    certificate: Path | str | None = None,
    private_key: Path | str | None = None,
    acme_enabled: bool = True,
) -> str:
    domain = validate_domain(domain)
    _validate_app(port, ui_path)
    cert_dir = LE_CONFIG_DIR / "live" / domain
    certificate = nginx_common.nginx_path(certificate or (cert_dir / "fullchain.pem"))
    private_key = nginx_common.nginx_path(private_key or (cert_dir / "privkey.pem"))
    acme_location = f"""    location ^~ /.well-known/acme-challenge/ {{
        root {WEBROOT};
        default_type text/plain;
        try_files $uri =404;
    }}

""" if acme_enabled else ""
    http_ipv6_listen = "    listen [::]:80;\n" if ipv6 else ""
    https_ipv6_listen = "    listen [::]:443 ssl;\n" if ipv6 else ""
    return f"""{MANAGED_MARKER}
server {{
    listen 80;
{http_ipv6_listen}    server_name {domain};
    access_log off;

{acme_location}    location / {{
        return 301 https://{domain}$request_uri;
    }}
}}

server {{
    listen 443 ssl;
{https_ipv6_listen}    server_name {domain};
    access_log off;

    ssl_certificate {certificate};
    ssl_certificate_key {private_key};
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:MihomoDomainSSL:10m;
    ssl_session_timeout 1d;

    location = / {{
        return 302 https://{domain}{ui_path};
    }}

    location = {ui_path.rstrip("/")} {{
        return 301 https://{domain}{ui_path};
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


def render_deploy_hook() -> str:
    return nginx_common.render_deploy_hook()


def _run(command: list[str], *, timeout: int = 300) -> subprocess.CompletedProcess:
    return nginx_common.run_checked(command, timeout=timeout, runner=run_command)


def _issue_domain_certificate(certbot: Path, cert_args: list[str], domain: str) -> None:
    """Issue the selected certificate lineage using staging or production ACME."""
    command = [*cert_args, "--cert-name", domain]
    if settings.USE_LETSENCRYPT_STAGING:
        command.append("--staging")
    _run(command, timeout=900)


def _curl_tls_args() -> list[str]:
    """Allow the untrusted staging CA only for the installer's local HTTPS probe."""
    return ["--insecure"] if settings.USE_LETSENCRYPT_STAGING else []


def _nginx_dump() -> str:
    return nginx_common.nginx_dump(NGINX, _run)


def _check_domain_available(dump: str, domain: str) -> None:
    """Refuse to shadow an existing vhost for this exact hostname."""
    uncommented = "\n".join(line.split("#", 1)[0] for line in dump.splitlines())
    if f"include {NGINX_CONFIG_DIR}/*.conf;" not in uncommented:
        raise RuntimeError(f"Nginx does not include {NGINX_CONFIG_DIR}/*.conf; refusing to guess an insertion point")
    if MANAGED_CONF.exists() or MANAGED_CONF.is_symlink():
        raise RuntimeError(f"Managed Nginx path already exists: {MANAGED_CONF}")
    for directive in re.findall(r"(?<![A-Za-z0-9_])server_name\s+([^;]+);", uncommented):
        names = [name.lower() for name in directive.split()]
        if domain in names or any(
            name.startswith(".") and (
                domain == name[1:] or (
                    domain.endswith(name) and "." not in domain[:-len(name)]
                )
            )
            for name in names
        ):
            raise RuntimeError(f"Nginx already has a virtual host for {domain}; refusing to take it over")
    # Wildcard names can also claim this hostname.
    if any(
        name.startswith("*.") and domain.endswith(name[1:])
        and "." not in domain[:-len(name[1:])]
        for line in re.findall(r"(?<![A-Za-z0-9_])server_name\s+([^;]+);", uncommented)
        for name in line.lower().split()
    ):
        raise RuntimeError(f"An existing wildcard Nginx virtual host may match {domain}; refusing to take it over")


def _write_atomic(path: Path, content: str, mode: int = 0o644) -> None:
    nginx_common.write_atomic(path, content, mode)


def _install_certbot() -> Path:
    return nginx_common.install_certbot(
        CERTBOT_VENV,
        runner=_run,
        package_spec="certbot>=2.0,<6",
    )


def _install_renewal_units(certbot: Path, created_files: list[Path]) -> None:
    nginx_common.install_renewal_units(
        certbot,
        created_files,
        le_args=LE_ARGS,
        service_path=RENEW_SERVICE,
        timer_path=RENEW_TIMER,
        systemctl=SYSTEMCTL,
        service_description="Renew Mihomo Subscription Generator TLS certificate",
        timer_description="Daily renewal check for Mihomo Subscription Generator TLS certificate",
        write_file=_write_atomic,
        runner=_run,
    )


def configure_domain_tls(
    domain: str,
    port: int,
    ui_path: str,
    *,
    certificate_path: Path | str | None = None,
    private_key_path: Path | str | None = None,
) -> Path:
    """Configure domain HTTPS using the shared TLS lifecycle."""
    domain = validate_domain(domain)
    if (certificate_path is not None or private_key_path is not None):
        if certificate_path is None or private_key_path is None:
            raise ValueError("Both certificate_path and private_key_path must be provided")
        selected_certificate = resolve_certificate(
            "domain", domain,
            certificate_path, private_key_path,
        )
    else:
        selected_certificate = None
    _validate_app(port, ui_path)
    ipv6: bool | None = None

    def get_ipv6() -> bool:
        nonlocal ipv6
        if ipv6 is None:
            ipv6 = ipv6_available()
        return ipv6

    def validate_issued_certificate(certificate: Path, host: str) -> None:
        san = _run([
            OPENSSL, "x509", "-in", str(certificate),
            "-noout", "-ext", "subjectAltName",
        ]).stdout
        if f"DNS:{host}" not in san:
            raise RuntimeError(
                "Issued certificate does not contain the requested DNS subjectAltName"
            )

    def build_certbot_args(certbot: Path) -> list[str]:
        return [
            str(certbot), *LE_ARGS, "certonly", "--non-interactive",
            "--agree-tos", "--register-unsafely-without-email",
            "--webroot", "--webroot-path", str(WEBROOT),
            "--domain", domain, "--deploy-hook", str(DEPLOY_HOOK),
        ]

    def build_probe(use_letsencrypt: bool) -> list[str]:
        tls_args = _curl_tls_args() if use_letsencrypt else ["--insecure"]
        return [
            CURL, *tls_args, "--noproxy", "*", "--fail", "--silent",
            "--show-error", "--output", "/dev/null", "--max-time", "15",
            "--connect-to", f"{domain}:443:127.0.0.1:443",
            f"https://{domain}{ui_path}login",
        ]

    return _configure_tls(
        host=domain, mode="domain",
        nginx_binary=NGINX, systemctl=SYSTEMCTL, apt_get=APT_GET,
        managed_conf=MANAGED_CONF,
        le_config_dir=LE_CONFIG_DIR, le_work_dir=LE_WORK_DIR,
        le_logs_dir=LE_LOGS_DIR, webroot=WEBROOT,
        deploy_hook=DEPLOY_HOOK, renew_service=RENEW_SERVICE,
        renew_timer=RENEW_TIMER, le_args=LE_ARGS, runner=_run,
        select_certificate=choose_certificate,
        selected_certificate=selected_certificate,
        check_topology=lambda: _check_domain_available(_nginx_dump(), domain),
        render_http=lambda: render_http_config(domain, ipv6=get_ipv6()),
        render_https=lambda **kwargs: render_https_config(
            domain, port, ui_path, ipv6=get_ipv6(), **kwargs
        ),
        install_certbot=_install_certbot,
        build_certbot_args=build_certbot_args,
        issue_certificate=_issue_domain_certificate,
        validate_certificate=validate_issued_certificate,
        build_probe=build_probe,
        install_renewal=_install_renewal_units,
        render_deploy_hook=render_deploy_hook,
        config_manager=NginxConfigManager(),
    )
