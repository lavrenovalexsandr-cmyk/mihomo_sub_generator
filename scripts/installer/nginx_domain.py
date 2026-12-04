#!/usr/bin/env python3
"""Domain-based HTTPS setup using an isolated Nginx vhost and Let's Encrypt."""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import tempfile
import venv
import secrets
import urllib.request
from pathlib import Path

from .commands import run_command

NGINX = "/usr/sbin/nginx"
SYSTEMCTL = "/usr/bin/systemctl"
APT_GET = "/usr/bin/apt-get"
CERTBOT_VENV = Path("/opt/mihomo-sub-generator-certbot")
WEBROOT = Path("/var/lib/mihomo-sub-generator-acme")
LE_CONFIG_DIR = Path("/etc/mihomo-sub-generator-tls")
LE_WORK_DIR = Path("/var/lib/mihomo-sub-generator-tls-work")
LE_LOGS_DIR = Path("/var/log/mihomo-sub-generator-tls")
LE_ARGS = ["--config-dir", str(LE_CONFIG_DIR), "--work-dir", str(LE_WORK_DIR), "--logs-dir", str(LE_LOGS_DIR)]
MANAGED_CONF = Path("/etc/nginx/conf.d/mihomo-sub-generator-domain.conf")
RENEW_SERVICE = Path("/etc/systemd/system/mihomo-sub-generator-certbot-renew.service")
RENEW_TIMER = Path("/etc/systemd/system/mihomo-sub-generator-certbot-renew.timer")
DEPLOY_HOOK = Path("/usr/local/sbin/mihomo-sub-generator-cert-deploy")
def render_deploy_hook() -> str:
    return """#!/bin/sh
set -eu
/usr/sbin/nginx -t
/usr/bin/systemctl reload nginx
"""


def validate_domain(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Domain must be a string")
    value = value.strip().rstrip(".").lower()
    try:
        value = value.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("Invalid internationalized domain name") from exc
    if len(value) > 253 or not re.fullmatch(
        r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", value
    ):
        raise ValueError("A fully qualified DNS domain name is required")
    return value


def _validate_app(port: int, ui_path: str) -> None:
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise ValueError("Invalid loopback application port")
    if not isinstance(ui_path, str) or not re.fullmatch(r"/[A-Za-z0-9_-]{24,64}/", ui_path):
        raise ValueError("Invalid administrative UI path")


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


def render_https_config(domain: str, port: int, ui_path: str, *, ipv6: bool = False) -> str:
    domain = validate_domain(domain)
    _validate_app(port, ui_path)
    cert_dir = str(LE_CONFIG_DIR / "live" / domain)
    http_ipv6_listen = "    listen [::]:80;\n" if ipv6 else ""
    https_ipv6_listen = "    listen [::]:443 ssl;\n" if ipv6 else ""
    return f"""# Managed by mihomo-sub-generator. Do not edit.
server {{
    listen 80;
{http_ipv6_listen}    server_name {domain};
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

server {{
    listen 443 ssl;
{https_ipv6_listen}    server_name {domain};
    access_log off;

    ssl_certificate {cert_dir}/fullchain.pem;
    ssl_certificate_key {cert_dir}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:MihomoDomainSSL:10m;
    ssl_session_timeout 1d;

    location / {{
        return 404;
    }}
}}
"""

def _run(command: list[str], *, timeout: int = 300) -> subprocess.CompletedProcess:
    try:
        return run_command(command, timeout=timeout, capture_output=True)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        detail = "; ".join(detail.splitlines()[-3:]) if detail else f"exit status {exc.returncode}"
        raise RuntimeError(f"{Path(command[0]).name} failed: {detail}") from exc



def _prepare_acme_webroot(webroot: Path, created_dirs: list[Path]) -> Path:
    """Create every ACME path with explicit traversal/read permissions.

    mkdir(mode=...) is filtered by the process umask, including intermediate
    directories created by parents=True. Nginx must be able to traverse each
    directory below /var/lib and read Certbot's HTTP-01 token files.
    """
    challenge = webroot / ".well-known" / "acme-challenge"
    for directory in (webroot, challenge.parent, challenge):
        directory.mkdir(mode=0o755, parents=False, exist_ok=False)
        created_dirs.append(directory)
        os.chmod(directory, 0o755)
    return challenge



def _capture_acme_preflight_diagnostics(
    host: str, challenge_dir: Path, probe: Path, error: Exception
) -> Path | None:
    """Persist the live Nginx/webroot state before the caller rolls it back."""
    if not LE_LOGS_DIR.is_dir():
        return None

    stamp = __import__("datetime").datetime.now(
        __import__("datetime").timezone.utc
    ).strftime("%Y%m%dT%H%M%SZ")
    report = LE_LOGS_DIR / f"acme-preflight-{stamp}-{secrets.token_hex(3)}.log"
    sections = [
        "Mihomo Subscription Generator ACME preflight diagnostics",
        f"UTC timestamp: {stamp}",
        f"Host header: {host}",
        f"Challenge directory: {challenge_dir}",
        f"Probe file: {probe}",
        f"Preflight exception: {type(error).__name__}: {error}",
        "",
    ]

    def capture(title: str, command: list[str]) -> None:
        sections.append(f"===== {title} =====")
        try:
            result = subprocess.run(
                command, check=False, capture_output=True, text=True, timeout=30
            )
            sections.append(f"exit status: {result.returncode}")
            sections.append((result.stdout or "").rstrip())
            if result.stderr:
                sections.append("--- stderr ---")
                sections.append(result.stderr.rstrip())
        except Exception as exc:
            sections.append(f"Could not run command: {type(exc).__name__}: {exc}")
        sections.append("")

    capture("ACTIVE NGINX CONFIGURATION (nginx -T)", [NGINX, "-T"])
    capture("NGINX CONFIG TEST", [NGINX, "-t"])
    capture(
        "WEBROOT PATH PERMISSIONS (namei)",
        ["/usr/bin/namei", "-l", str(probe)],
    )
    capture(
        "WEBROOT DIRECTORY AND PROBE METADATA (stat)",
        ["/usr/bin/stat", "-c", "%A %a %U:%G %n", str(WEBROOT),
         str(WEBROOT / ".well-known"), str(challenge_dir), str(probe)],
    )
    capture(
        "ENABLED NGINX SITE LINKS",
        ["/usr/bin/find", "/etc/nginx/sites-enabled", "-maxdepth", "1",
         "-mindepth", "1", "-ls"],
    )
    capture(
        "NGINX SERVICE STATUS",
        [SYSTEMCTL, "status", "nginx", "--no-pager", "-l"],
    )
    try:
        report.write_text("\n".join(sections) + "\n", encoding="utf-8")
        os.chmod(report, 0o600)
        return report
    except OSError:
        return None



def _verify_acme_webroot(host: str, challenge_dir: Path) -> None:
    """Prove that the active Nginx vhost serves a readable ACME file."""
    probe_name = f"mihomo-probe-{secrets.token_urlsafe(24)}"
    probe = challenge_dir / probe_name
    payload = f"mihomo-sub-generator-acme-check:{secrets.token_urlsafe(24)}".encode()
    try:
        probe.write_bytes(payload)
        os.chmod(probe, 0o644)
        request = urllib.request.Request(
            f"http://127.0.0.1/.well-known/acme-challenge/{probe_name}",
            headers={"Host": host},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=5) as response:
            body = response.read()
            status = response.status
        if status != 200 or body != payload:
            raise RuntimeError(
                f"Nginx ACME preflight returned HTTP {status} or unexpected content"
            )
    except Exception as exc:
        diagnostic = _capture_acme_preflight_diagnostics(
            host, challenge_dir, probe, exc
        )
        detail = f" Diagnostic snapshot: {diagnostic}" if diagnostic else ""
        raise RuntimeError(
            "ACME webroot preflight failed: Nginx cannot return the test challenge "
            "file with HTTP 200. Certbot was not started." + detail
        ) from exc
    finally:
        probe.unlink(missing_ok=True)


def _run_certbot(command: list[str], *, timeout: int = 900) -> subprocess.CompletedProcess:
    """Run Certbot with readable 0644 challenge files, independent of caller umask."""
    previous_umask = os.umask(0o022)
    try:
        return _run(command, timeout=timeout)
    finally:
        os.umask(previous_umask)


def _nginx_dump() -> str:
    result = _run([NGINX, "-T"])
    return result.stdout + "\n" + result.stderr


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


def _install_certbot() -> Path:
    if not CERTBOT_VENV.exists():
        venv.EnvBuilder(with_pip=True).create(CERTBOT_VENV)
    certbot = CERTBOT_VENV / "bin" / "certbot"
    pip = CERTBOT_VENV / "bin" / "pip"
    _run([str(pip), "install", "--disable-pip-version-check", "--upgrade", "certbot>=2.0,<6"], timeout=900)
    _run([str(certbot), "--version"])
    return certbot


def _install_renewal_units(certbot: Path, created_files: list[Path]) -> None:
    service = f"""[Unit]
Description=Renew Mihomo Subscription Generator TLS certificate

[Service]
Type=oneshot
UMask=0022
ExecStart={certbot} {" ".join(LE_ARGS)} renew --quiet
"""
    timer = """[Unit]
Description=Daily renewal check for Mihomo Subscription Generator TLS certificate

[Timer]
OnCalendar=daily
RandomizedDelaySec=1h
Persistent=true

[Install]
WantedBy=timers.target
"""
    _write_atomic(RENEW_SERVICE, service)
    created_files.append(RENEW_SERVICE)
    _write_atomic(RENEW_TIMER, timer)
    created_files.append(RENEW_TIMER)
    _run([SYSTEMCTL, "daemon-reload"])
    _run([SYSTEMCTL, "enable", "--now", RENEW_TIMER.name])


def configure_domain_tls(domain: str, port: int, ui_path: str) -> None:
    """Issue a domain certificate and add only this domain's Nginx vhost."""
    domain = validate_domain(domain)
    _validate_app(port, ui_path)
    if not Path(NGINX).is_file():
        answer = input(
            "Nginx is not installed. Install the Ubuntu/Debian nginx package? "
            "[y/N] (enter y or n; Enter = n): "
        ).strip().lower()
        if answer not in {"y", "yes"}:
            raise RuntimeError("Nginx installation was declined; aborting the initial installation")
        _run([APT_GET, "update"], timeout=900)
        _run([APT_GET, "install", "-y", "nginx"], timeout=900)
    if not Path(NGINX).is_file() or not Path(SYSTEMCTL).is_file():
        raise RuntimeError("Nginx or systemd is unavailable")

    _check_domain_available(_nginx_dump(), domain)
    for path in (LE_CONFIG_DIR, LE_WORK_DIR, LE_LOGS_DIR, WEBROOT):
        if path.exists() or path.is_symlink():
            raise RuntimeError(f"An existing Certbot path would conflict: {path}")
    for path in (DEPLOY_HOOK, RENEW_SERVICE, RENEW_TIMER):
        if path.exists() or path.is_symlink():
            raise RuntimeError(f"Refusing to overwrite existing renewal path: {path}")

    nginx_was_active = subprocess.run([SYSTEMCTL, "is-active", "--quiet", "nginx"], check=False).returncode == 0
    nginx_was_enabled = subprocess.run([SYSTEMCTL, "is-enabled", "--quiet", "nginx"], check=False).returncode == 0
    created_dirs: list[Path] = []
    created_files: list[Path] = []
    certbot: Path | None = None
    timer_attempted = False
    try:
        # Keep the diagnostic log directory after rollback so the user can
        # inspect the exact ACME failure using the same path for domain and IP TLS.
        LE_LOGS_DIR.mkdir(mode=0o700, parents=False, exist_ok=False)
        for directory, mode in (
            (LE_CONFIG_DIR, 0o700), (LE_WORK_DIR, 0o700),
        ):
            directory.mkdir(mode=mode, parents=False, exist_ok=False)
            created_dirs.append(directory)
        challenge = _prepare_acme_webroot(WEBROOT, created_dirs)

        ipv6 = ipv6_available()
        _write_atomic(MANAGED_CONF, render_http_config(domain, ipv6=ipv6))
        created_files.append(MANAGED_CONF)
        _run([NGINX, "-t"])
        if nginx_was_active:
            _run([SYSTEMCTL, "reload", "nginx"])
        else:
            _run([SYSTEMCTL, "enable", "--now", "nginx"])

        _verify_acme_webroot(domain, challenge)
        certbot = _install_certbot()
        _write_atomic(DEPLOY_HOOK, render_deploy_hook(), 0o750)
        created_files.append(DEPLOY_HOOK)
        cert_args = [
            str(certbot), *LE_ARGS, "certonly", "--non-interactive",
            "--agree-tos", "--register-unsafely-without-email",
            "--webroot", "--webroot-path", str(WEBROOT),
            "--domain", domain, "--deploy-hook", str(DEPLOY_HOOK),
        ]
        _run_certbot([*cert_args, "--cert-name", "mihomo-domain-staging", "--staging"], timeout=900)
        _run_certbot([*cert_args, "--cert-name", domain], timeout=900)
        _run([str(certbot), *LE_ARGS, "delete", "--non-interactive",
              "--cert-name", "mihomo-domain-staging"], timeout=120)

        cert = LE_CONFIG_DIR / "live" / domain / "fullchain.pem"
        key = LE_CONFIG_DIR / "live" / domain / "privkey.pem"
        if not cert.is_file() or not key.is_file():
            raise RuntimeError("Certbot did not create the expected domain certificate and key")
        san = _run(["/usr/bin/openssl", "x509", "-in", str(cert), "-noout",
                    "-ext", "subjectAltName"]).stdout
        if f"DNS:{domain}" not in san:
            raise RuntimeError("Issued certificate does not contain the requested DNS subjectAltName")

        _write_atomic(MANAGED_CONF, render_https_config(domain, port, ui_path, ipv6=ipv6))
        _run([NGINX, "-t"])
        _run([SYSTEMCTL, "reload", "nginx"])
        timer_attempted = True
        _install_renewal_units(certbot, created_files)
    except Exception:
        if timer_attempted:
            subprocess.run([SYSTEMCTL, "disable", "--now", RENEW_TIMER.name],
                           check=False, capture_output=True, text=True)
        # The complete temporary Certbot config directory is removed below.
        # Do not run "certbot delete" here: it can overwrite the original
        # challenge failure in letsencrypt.log with a secondary missing-cert error.
        for path in reversed(created_files):
            path.unlink(missing_ok=True)
        for path in reversed(created_dirs):
            shutil.rmtree(path, ignore_errors=True)
        subprocess.run([SYSTEMCTL, "daemon-reload"], check=False, capture_output=True, text=True)
        test = subprocess.run([NGINX, "-t"], check=False, capture_output=True, text=True)
        if test.returncode == 0:
            if nginx_was_active:
                subprocess.run([SYSTEMCTL, "reload", "nginx"], check=False,
                               capture_output=True, text=True)
            else:
                subprocess.run([SYSTEMCTL, "stop", "nginx"], check=False,
                               capture_output=True, text=True)
                if not nginx_was_enabled:
                    subprocess.run([SYSTEMCTL, "disable", "nginx"], check=False,
                                   capture_output=True, text=True)
        raise
