#!/usr/bin/env python3
"""Domain-based HTTPS setup using an isolated Nginx vhost and Let's Encrypt."""
from __future__ import annotations

import re
import shutil
import socket
import subprocess
from pathlib import Path

from .commands import run_command
from . import nginx_common
from .validation import normalize_domain
from .nginx_config import NginxConfigManager
from .certificates import choose_certificate
from .nginx_common import (
    APT_GET, CERTBOT_VENV, DEPLOY_HOOK, LE_CONFIG_DIR, LE_LOGS_DIR,
    LE_WORK_DIR, NGINX, RENEW_SERVICE, RENEW_TIMER, SYSTEMCTL, WEBROOT,
)

LE_ARGS = nginx_common.letsencrypt_args(LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR)

# Temporary debugging mode: use an untrusted Let's Encrypt staging certificate.
# Set to False to issue a trusted production certificate when testing is complete.
USE_LETSENCRYPT_STAGING = True

MANAGED_CONF = Path("/etc/nginx/conf.d/mihomo-sub-generator-domain.conf")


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
    return f"""# Managed by mihomo-sub-generator. Do not edit.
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
    return f"""# Managed by mihomo-sub-generator. Do not edit.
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
    if USE_LETSENCRYPT_STAGING:
        command.append("--staging")
    _run(command, timeout=900)


def _curl_tls_args() -> list[str]:
    """Allow the untrusted staging CA only for the installer's local HTTPS probe."""
    return ["--insecure"] if USE_LETSENCRYPT_STAGING else []


def _nginx_dump() -> str:
    return nginx_common.nginx_dump(NGINX, _run)


def _check_domain_available(dump: str, domain: str) -> None:
    """Refuse to shadow an existing vhost for this exact hostname."""
    uncommented = "\n".join(line.split("#", 1)[0] for line in dump.splitlines())
    if f"include /etc/nginx/conf.d/*.conf;" not in uncommented:
        raise RuntimeError("Nginx does not include /etc/nginx/conf.d/*.conf; refusing to guess an insertion point")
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


def configure_domain_tls(domain: str, port: int, ui_path: str) -> Path:
    """Configure HTTPS for a domain using a shared certificate selection flow."""
    domain = validate_domain(domain)
    _validate_app(port, ui_path)
    nginx_common.ensure_nginx_installed(NGINX, APT_GET, _run)
    if not Path(NGINX).is_file() or not Path(SYSTEMCTL).is_file():
        raise RuntimeError("Nginx or systemd is unavailable")

    _check_domain_available(_nginx_dump(), domain)
    selected_certificate = choose_certificate("domain", domain)
    use_letsencrypt = selected_certificate is None

    if use_letsencrypt:
        nginx_common.ensure_paths_absent(
            (LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR, WEBROOT),
            "An existing Certbot path would conflict",
        )
        nginx_common.ensure_paths_absent(
            (DEPLOY_HOOK, RENEW_SERVICE, RENEW_TIMER),
            "Refusing to overwrite existing renewal path",
        )

    nginx_was_active = subprocess.run(
        [SYSTEMCTL, "is-active", "--quiet", "nginx"], check=False
    ).returncode == 0
    nginx_was_enabled = subprocess.run(
        [SYSTEMCTL, "is-enabled", "--quiet", "nginx"], check=False
    ).returncode == 0
    created_dirs: list[Path] = []
    created_files: list[Path] = []
    certbot: Path | None = None
    certificate_issued = False
    timer_attempted = False
    config_manager = NginxConfigManager()
    try:
        ipv6 = ipv6_available()
        if use_letsencrypt:
            nginx_common.create_acme_directories(
                LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR, WEBROOT, created_dirs
            )
            config_manager.install(MANAGED_CONF, render_http_config(domain, ipv6=ipv6))
        else:
            config_manager.install(
                MANAGED_CONF,
                render_https_config(
                    domain, port, ui_path,
                    ipv6=ipv6,
                    certificate=selected_certificate.certificate,
                    private_key=selected_certificate.private_key,
                    acme_enabled=False,
                ),
            )
        created_files.append(MANAGED_CONF)

        if not nginx_was_active:
            _run([SYSTEMCTL, "enable", "--now", "nginx"])

        if use_letsencrypt:
            certbot = _install_certbot()
            _write_atomic(DEPLOY_HOOK, render_deploy_hook(), 0o750)
            created_files.append(DEPLOY_HOOK)
            cert_args = [
                str(certbot), *LE_ARGS, "certonly", "--non-interactive",
                "--agree-tos", "--register-unsafely-without-email",
                "--webroot", "--webroot-path", str(WEBROOT),
                "--domain", domain, "--deploy-hook", str(DEPLOY_HOOK),
            ]
            _issue_domain_certificate(certbot, cert_args, domain)
            certificate_issued = True
            certificate = LE_CONFIG_DIR / "live" / domain / "fullchain.pem"
            private_key = LE_CONFIG_DIR / "live" / domain / "privkey.pem"
            if not certificate.is_file() or not private_key.is_file():
                raise RuntimeError("Certbot did not create the expected domain certificate and key")
            san = _run([
                "/usr/bin/openssl", "x509", "-in", str(certificate),
                "-noout", "-ext", "subjectAltName",
            ]).stdout
            if f"DNS:{domain}" not in san:
                raise RuntimeError("Issued certificate does not contain the requested DNS subjectAltName")
            config_manager.update(
                MANAGED_CONF,
                render_https_config(
                    domain, port, ui_path, ipv6=ipv6,
                    certificate=certificate, private_key=private_key,
                ),
            )
        else:
            certificate = selected_certificate.certificate
            private_key = selected_certificate.private_key

        curl_tls_args = _curl_tls_args() if use_letsencrypt else ["--insecure"]
        _run([
            "/usr/bin/curl", *curl_tls_args, "--noproxy", "*", "--fail", "--silent", "--show-error",
            "--output", "/dev/null", "--max-time", "15",
            "--connect-to", f"{domain}:443:127.0.0.1:443",
            f"https://{domain}{ui_path}login",
        ], timeout=20)
        if use_letsencrypt:
            timer_attempted = True
            _install_renewal_units(certbot, created_files)
    except Exception:
        if timer_attempted:
            subprocess.run(
                [SYSTEMCTL, "disable", "--now", RENEW_TIMER.name],
                check=False, capture_output=True, text=True,
            )
        if certificate_issued and certbot is not None:
            subprocess.run(
                [str(certbot), *LE_ARGS, "delete", "--non-interactive", "--cert-name", domain],
                check=False, capture_output=True, text=True, timeout=120,
            )
        if MANAGED_CONF in created_files:
            config_manager.remove(MANAGED_CONF)
            created_files.remove(MANAGED_CONF)
        for path in reversed(created_files):
            path.unlink(missing_ok=True)
        for path in reversed(created_dirs):
            shutil.rmtree(path, ignore_errors=True)
        subprocess.run(
            [SYSTEMCTL, "daemon-reload"], check=False, capture_output=True, text=True
        )
        if not nginx_was_active:
            subprocess.run(
                [SYSTEMCTL, "stop", "nginx"], check=False, capture_output=True, text=True
            )
            if not nginx_was_enabled:
                subprocess.run(
                    [SYSTEMCTL, "disable", "nginx"], check=False, capture_output=True, text=True
                )
        raise

    return MANAGED_CONF
