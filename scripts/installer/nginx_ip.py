#!/usr/bin/env python3
"""Conservative IPv4 HTTPS setup for a fresh Nginx installation.

This module deliberately refuses to take over an existing HTTPS topology. IP
literals do not provide a usable TLS SNI value, so the certificate must be
served by the IPv4 default TLS server.
"""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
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
MANAGED_CONF = Path("/etc/nginx/conf.d/mihomo-sub-generator-ip.conf")
RENEW_SERVICE = Path("/etc/systemd/system/mihomo-sub-generator-certbot-renew.service")
RENEW_TIMER = Path("/etc/systemd/system/mihomo-sub-generator-certbot-renew.timer")
DEPLOY_HOOK = Path("/usr/local/sbin/mihomo-sub-generator-cert-deploy")
DEFAULT_LINK = Path("/etc/nginx/sites-enabled/default")
DEFAULT_TARGET = Path("/etc/nginx/sites-available/default")


def validate_ipv4(value: str) -> str:
    parsed = ipaddress.ip_address(value)
    if not isinstance(parsed, ipaddress.IPv4Address) or not parsed.is_global:
        raise ValueError("IP TLS mode currently requires a public global IPv4 address")
    return str(parsed)


def render_deploy_hook() -> str:
    return """#!/bin/sh
set -eu
/usr/sbin/nginx -t
/usr/bin/systemctl reload nginx
"""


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
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise ValueError("Invalid loopback application port")
    if not isinstance(ui_path, str) or not re.fullmatch(r"/[A-Za-z0-9_-]{24,64}/", ui_path):
        raise ValueError("Invalid administrative UI path")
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
        if detail:
            detail = "; ".join(detail.splitlines()[-3:])
        else:
            detail = f"exit status {exc.returncode}"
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
    _run([str(pip), "install", "--disable-pip-version-check", "--upgrade", "certbot>=5.4,<6"], timeout=900)
    version = _run([str(certbot), "--version"]).stdout.strip()
    try:
        major, minor = (int(part) for part in version.split()[-1].split(".")[:2])
    except (ValueError, IndexError) as exc:
        raise RuntimeError("Unable to verify Certbot version") from exc
    if (major, minor) < (5, 4):
        raise RuntimeError(f"Certbot {version} lacks IP webroot support; version 5.4 or newer is required")
    return certbot


def _install_renewal_units(certbot: Path, created_files: list[Path]) -> None:
    service = f"""[Unit]
Description=Renew Mihomo Subscription Generator IP TLS certificate

[Service]
Type=oneshot
UMask=0022
ExecStart={certbot} {" ".join(LE_ARGS)} renew --quiet
"""
    timer = """[Unit]
Description=Daily renewal check for Mihomo Subscription Generator IP TLS certificate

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


def configure_ip_tls(ip: str, port: int, ui_path: str) -> None:
    """Configure HTTPS only when the Nginx host is demonstrably fresh.

    Nginx package installation is explicitly confirmed when it is absent.
    Existing custom Nginx sites or TLS listeners cause a safe refusal.
    """
    ip = validate_ipv4(ip)
    nginx_was_installed = Path(NGINX).is_file()
    if not nginx_was_installed:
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
        # Keep Certbot diagnostics across failed attempts. The log directory is
        # deliberately reusable; certificate state, work state and webroot are not.
        for cert_path in (LE_CONFIG_DIR, LE_WORK_DIR, WEBROOT):
            if cert_path.exists() or cert_path.is_symlink():
                raise RuntimeError(f"An existing Certbot certificate path would conflict: {cert_path}")
        if LE_LOGS_DIR.is_symlink() or (LE_LOGS_DIR.exists() and not LE_LOGS_DIR.is_dir()):
            raise RuntimeError(f"Certbot log path is not a directory: {LE_LOGS_DIR}")
        LE_LOGS_DIR.mkdir(mode=0o700, parents=False, exist_ok=True)
        os.chmod(LE_LOGS_DIR, 0o700)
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
        for directory, mode in (
            (LE_CONFIG_DIR, 0o700),
            (LE_WORK_DIR, 0o700),
        ):
            directory.mkdir(mode=mode, parents=False, exist_ok=False)
            created_directories.append(directory)
        challenge = _prepare_acme_webroot(WEBROOT, created_directories)
        for managed_path in (DEPLOY_HOOK, RENEW_SERVICE, RENEW_TIMER):
            if managed_path.exists() or managed_path.is_symlink():
                raise RuntimeError(f"Refusing to overwrite existing renewal path: {managed_path}")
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
        _verify_acme_webroot(ip, challenge)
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
        _run_certbot([
            *certbot_args,
            "--cert-name", "mihomo-ip-staging",
            "--staging",
        ], timeout=900)
        _run_certbot([*certbot_args, "--cert-name", ip], timeout=900)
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
        renewal_timer_enable_attempted = True
        _install_renewal_units(certbot, created_files)
    except Exception:
        if renewal_timer_enable_attempted:
            subprocess.run([SYSTEMCTL, "disable", "--now", RENEW_TIMER.name],
                           check=False, capture_output=True, text=True)
        # The complete temporary Certbot config directory is removed below.
        # Do not run "certbot delete" here: it can overwrite the original
        # challenge failure in letsencrypt.log with a secondary missing-cert error.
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
