#!/usr/bin/env python3
"""Safe IPv4 HTTPS setup that preserves unrelated Nginx virtual hosts.

IP literals do not provide a usable TLS SNI value, so the certificate must be
served by the IPv4 default TLS server. Existing HTTPS listeners are therefore
a hard conflict; unrelated HTTP-only vhosts can remain enabled.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from .commands import run_command
from . import nginx_common
from .validation import validate_public_ipv4
from .nginx_config import NginxConfigManager
from .certificates import choose_certificate
from .nginx_common import (
    APT_GET, CERTBOT_VENV, DEPLOY_HOOK, LE_CONFIG_DIR, LE_LOGS_DIR,
    LE_WORK_DIR, NGINX, RENEW_SERVICE, RENEW_TIMER, SYSTEMCTL, WEBROOT,
)

LE_ARGS = nginx_common.letsencrypt_args(LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR)

# Temporary test mode: use the untrusted Let's Encrypt staging CA.
# Set to False after testing to request a publicly trusted production certificate.
USE_LETSENCRYPT_STAGING = True
MANAGED_CONF = Path("/etc/nginx/conf.d/mihomo-sub-generator-ip.conf")


def validate_ipv4(value: str) -> str:
    return validate_public_ipv4(value)


def render_deploy_hook() -> str:
    return nginx_common.render_deploy_hook()


def render_http_config(ip: str) -> str:
    ip = validate_ipv4(ip)
    return f"""# Managed by mihomo-sub-generator. Do not edit.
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
    return f"""# Managed by mihomo-sub-generator. Do not edit.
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
    if USE_LETSENCRYPT_STAGING:
        command.append("--staging")
    _run(command, timeout=900)


def _curl_tls_args() -> list[str]:
    """Allow the untrusted staging CA only for the installer's local HTTPS probe."""
    return ["--insecure"] if USE_LETSENCRYPT_STAGING else []


def _nginx_dump() -> str:
    return nginx_common.nginx_dump(NGINX, _run)


def _check_fresh_nginx_topology(
    dump: str,
    *,
    conf_dir: Path = Path("/etc/nginx/conf.d"),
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


def configure_ip_tls(ip: str, port: int, ui_path: str) -> Path:
    """Configure IP HTTPS using the shared certificate selection flow."""
    ip = validate_ipv4(ip)
    nginx_common.ensure_nginx_installed(NGINX, APT_GET, _run)

    if not Path(NGINX).is_file() or not Path(SYSTEMCTL).is_file():
        raise RuntimeError("Nginx or systemd is unavailable")
    # Inspect the complete configuration before changing the service state.
    # Do not start a pre-existing stopped Nginx instance just to discover that
    # its virtual-host topology is incompatible.
    dump = _nginx_dump()
    _check_fresh_nginx_topology(dump, ip=ip)

    selected_certificate = choose_certificate("ip", ip)
    use_letsencrypt = selected_certificate is None
    if use_letsencrypt:
        nginx_common.ensure_paths_absent(
            (LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR, WEBROOT),
            "An existing Certbot certificate path would conflict",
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

    config_manager = NginxConfigManager()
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
                LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR, WEBROOT, created_directories
            )
            config_manager.install(MANAGED_CONF, render_http_config(ip))
        else:
            config_manager.install(
                MANAGED_CONF,
                render_https_config(
                    ip, port, ui_path,
                    certificate=selected_certificate.certificate,
                    private_key=selected_certificate.private_key,
                    acme_enabled=False,
                ),
            )
        created_files.append(MANAGED_CONF)

        if not nginx_was_active:
            nginx_started_by_installer = True
            nginx_enabled_by_installer = not nginx_was_enabled
            _run([SYSTEMCTL, "enable", "--now", "nginx"])

        if use_letsencrypt:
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
            _issue_ip_certificate(certbot, certbot_args, ip)
            certificate_issued = True
            certificate = LE_CONFIG_DIR / "live" / ip / "fullchain.pem"
            private_key = LE_CONFIG_DIR / "live" / ip / "privkey.pem"
            if not certificate.is_file() or not private_key.is_file():
                raise RuntimeError("Certbot did not create the expected IP certificate and key")
            san = _run([
                "/usr/bin/openssl", "x509", "-in", str(certificate),
                "-noout", "-ext", "subjectAltName",
            ]).stdout
            if f"IP Address:{ip}" not in san:
                raise RuntimeError("Issued certificate does not contain the requested IP subjectAltName")
            config_manager.update(
                MANAGED_CONF,
                render_https_config(
                    ip, port, ui_path, certificate=certificate, private_key=private_key
                ),
            )
        else:
            certificate = selected_certificate.certificate
            private_key = selected_certificate.private_key

        # IP TLS has no SNI; validate the reverse-proxied page against the
        # default certificate locally, without relying on NAT loopback.
        curl_tls_args = _curl_tls_args() if use_letsencrypt else ["--insecure"]
        _run([
            "/usr/bin/curl", *curl_tls_args, "--noproxy", "*", "--fail", "--silent",
            "--show-error", "--output", "/dev/null", "--max-time", "15",
            "--connect-to", f"{ip}:443:127.0.0.1:443",
            f"https://{ip}{ui_path}login",
        ], timeout=20)
        if use_letsencrypt:
            renewal_timer_enable_attempted = True
            _install_renewal_units(certbot, created_files)
    except Exception:
        if renewal_timer_enable_attempted:
            subprocess.run(
                [SYSTEMCTL, "disable", "--now", RENEW_TIMER.name],
                check=False, capture_output=True, text=True,
            )
        if certificate_issued and certbot is not None:
            subprocess.run(
                [str(certbot), *LE_ARGS, "delete", "--non-interactive", "--cert-name", ip],
                check=False, capture_output=True, text=True, timeout=120,
            )
        if MANAGED_CONF in created_files:
            config_manager.remove(MANAGED_CONF)
            created_files.remove(MANAGED_CONF)
        for created_file in reversed(created_files):
            created_file.unlink(missing_ok=True)
        for directory in reversed(created_directories):
            shutil.rmtree(directory, ignore_errors=True)
        subprocess.run(
            [SYSTEMCTL, "daemon-reload"], check=False, capture_output=True, text=True
        )
        if nginx_started_by_installer:
            subprocess.run(
                [SYSTEMCTL, "stop", "nginx"], check=False, capture_output=True, text=True
            )
        if nginx_enabled_by_installer:
            subprocess.run(
                [SYSTEMCTL, "disable", "nginx"], check=False, capture_output=True, text=True
            )
        raise

    return MANAGED_CONF
