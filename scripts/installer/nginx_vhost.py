#!/usr/bin/env python3
"""Standalone, installer-owned Nginx virtual host for the generator."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from .commands import run_command
from .file_ops import atomic_write_text
from .nginx_shared import (
    NGINX, SYSTEMCTL, CURL, _config_sources, _server_blocks, _listen_is_https,
)
from .nginx_domain import validate_domain
from .nginx_ip import validate_ipv4

CONFIG_FILE = Path("/etc/nginx/sites-available/mihomo-sub-generator.conf")
ENABLED_FILE = Path("/etc/nginx/sites-enabled/mihomo-sub-generator.conf")
MARKER = "# Managed by mihomo-sub-generator. Do not edit manually."


def render_vhost(mode: str, host: str, port: int, ui_path: str,
                 certificate: str, certificate_key: str,
                 certificate_source: str = "existing") -> str:
    if mode not in {"ip", "domain"}:
        raise ValueError("Access mode must be ip or domain")
    if certificate_source not in {"existing", "letsencrypt"}:
        raise ValueError("Unknown TLS certificate source")
    if mode == "ip":
        host = validate_ipv4(host)
    else:
        host = validate_domain(host)
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise ValueError("Invalid loopback application port")
    if not re.fullmatch(r"/[A-Za-z0-9_-]{24,64}/", ui_path):
        raise ValueError("Invalid administrative UI path")
    for value in (certificate, certificate_key):
        if (not isinstance(value, str) or not value.startswith("/")
                or "\\" in value
                or any(char.isspace() or char in "'\";{}#$" for char in value)):
            raise ValueError("TLS certificate paths must be absolute safe paths without whitespace or Nginx metacharacters")
    base = ui_path.rstrip("/")
    http_block = ""
    if certificate_source == "letsencrypt":
        http_block = f"""server {{
    listen 80;
    listen [::]:80;
    server_name {host};

    location ^~ /.well-known/acme-challenge/ {{
        root /var/lib/letsencrypt;
        default_type text/plain;
        try_files $uri =404;
    }}

    location / {{
        return 404;
    }}
}}

"""
    return f"""{MARKER}
{http_block}server {{
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name {host};

    ssl_certificate {certificate};
    ssl_certificate_key {certificate_key};

    location = {base} {{
        access_log off;
        return 301 {ui_path};
    }}

    location ^~ {ui_path} {{
        access_log off;
        proxy_pass http://127.0.0.1:{port};
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_redirect off;
    }}
}}
"""


def _validate_certificate(mode: str, host: str, certificate: str, key: str) -> None:
    cert_path, key_path = Path(certificate), Path(key)
    if not cert_path.is_file() or not os.access(cert_path, os.R_OK):
        raise RuntimeError("TLS certificate file does not exist or is not readable")
    if not key_path.is_file() or not os.access(key_path, os.R_OK):
        raise RuntimeError("TLS private key file does not exist or is not readable")
    try:
        subprocess.run(
            ["/usr/bin/openssl", "x509", "-in", certificate, "-noout", "-checkend", "0"],
            check=True, capture_output=True, text=True, timeout=15,
        )
        result = subprocess.run(
            ["/usr/bin/openssl", "x509", "-in", certificate, "-noout", "-ext", "subjectAltName"],
            check=True, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("TLS certificate is expired, invalid, or cannot be inspected") from exc
    expected = f"IP Address:{host}" if mode == "ip" else f"DNS:{host}"
    entries = re.findall(r"(?:DNS|IP Address):[^,\s]+", result.stdout)
    if expected not in entries:
        raise RuntimeError(f"TLS certificate SAN must contain exact {expected}")


def _check_server_name_conflict(host: str, *, listen_port: int = 443) -> None:
    result = run_command([NGINX, "-T"], timeout=30, capture_output=True)
    stdout, stderr = result.stdout or "", result.stderr or ""
    dump = stdout if stdout.count("# configuration file ") >= stderr.count("# configuration file ") else stderr
    if "# configuration file " not in dump:
        raise RuntimeError("nginx -T did not expose configuration sources; refusing to guess conflicts")
    for source, section in _config_sources(dump):
        if source.resolve() == CONFIG_FILE:
            continue
        if not source.is_file():
            continue
        for block in _server_blocks(source, section):
            listens = [d for d in block.directives if d and d[0] == "listen"]
            if listen_port == 443:
                claimed_listener = any(_listen_is_https(d, False) for d in listens)
            else:
                claimed_listener = any(
                    any((token == "80" or token == "*:80" or (token.endswith(":80") and (token[0].isdigit() or token.startswith("[")))) for token in d[1:])
                    for d in listens
                )
            if not claimed_listener:
                continue
            names = [name.lower() for d in block.directives if d and d[0] == "server_name" for name in d[1:]]
            for name in names:
                normalized = host.lower()
                matches = (
                    name == normalized
                    or name == f".{normalized}"
                    or (name.startswith("*.") and normalized.endswith(name[1:]))
                    or (name.startswith(".") and normalized.endswith(name))
                    or (name.endswith(".*") and normalized.startswith(name[:-1]))
                )
                if name.startswith("~"):
                    pattern = name[2:] if name.startswith("~*") else name[1:]
                    try:
                        matches = matches or re.search(pattern, normalized, re.IGNORECASE) is not None
                    except re.error as exc:
                        protocol = "HTTPS" if listen_port == 443 else "HTTP"
                        raise RuntimeError(
                            f"Cannot safely evaluate an {protocol} server_name regex in {source}"
                        ) from exc
                if matches:
                    protocol = "HTTPS" if listen_port == 443 else "HTTP"
                    raise RuntimeError(
                        f"Another {protocol} server block already claims {host} ({source}); "
                        "remove the conflict or choose another domain"
                    )


def _expected_old_config(old: dict) -> str:
    return render_vhost(
        old["access_mode"], old["access_host"], old["internal_port"], old["ui_path"],
        old["nginx_certificate_file"], old["nginx_key_file"],
        old.get("nginx_certificate_source") or "existing",
    )


def apply_nginx_vhost(
    mode: str, host: str, port: int, ui_path: str, certificate: str, key: str,
    *, previous: dict | None = None, check_public_health: bool = True,
    certificate_source: str = "existing",
) -> tuple[str, str]:
    """Create/update only this installer's dedicated vhost and enabled symlink."""
    if not Path(NGINX).is_file():
        raise RuntimeError("Nginx is not installed")
    if not Path(SYSTEMCTL).is_file():
        raise RuntimeError("systemd is unavailable")
    for directory in (CONFIG_FILE.parent, ENABLED_FILE.parent):
        if directory.is_symlink() or not directory.is_dir():
            raise RuntimeError(f"Nginx configuration directory is missing or unsafe: {directory}")
    if subprocess.run([SYSTEMCTL, "is-active", "--quiet", "nginx"], check=False).returncode:
        raise RuntimeError("Nginx is not active")
    _validate_certificate(mode, host, certificate, key)

    previous_config = None
    previous_link = None
    if previous:
        if previous.get("nginx_config_file") != str(CONFIG_FILE) or previous.get("nginx_enabled_file") != str(ENABLED_FILE):
            raise RuntimeError("Saved Nginx ownership metadata does not match the dedicated managed paths")
        if CONFIG_FILE.is_symlink() or (ENABLED_FILE.exists() and not ENABLED_FILE.is_symlink()):
            raise RuntimeError("Managed Nginx path was replaced by a non-regular file; refusing to overwrite")
        if CONFIG_FILE.exists():
            if CONFIG_FILE.read_text(encoding="utf-8") != _expected_old_config(previous):
                raise RuntimeError("Managed Nginx configuration was modified manually; refusing to overwrite")
            previous_config = CONFIG_FILE.read_bytes()
        if ENABLED_FILE.is_symlink():
            if ENABLED_FILE.resolve(strict=False) != CONFIG_FILE:
                raise RuntimeError("Managed Nginx enabled symlink points elsewhere; refusing to replace it")
            previous_link = os.readlink(ENABLED_FILE)
    elif CONFIG_FILE.exists() or CONFIG_FILE.is_symlink() or ENABLED_FILE.exists() or ENABLED_FILE.is_symlink():
        raise RuntimeError("A file already occupies the dedicated Nginx path but is not recorded as installer-owned")

    config_existed = CONFIG_FILE.exists()
    link_existed = ENABLED_FILE.is_symlink()
    new_config = render_vhost(mode, host, port, ui_path, certificate, key, certificate_source)
    temp_link = ENABLED_FILE.with_name(ENABLED_FILE.name + ".tmp")
    try:
        # When the recorded file is missing, defer nginx -T until it has been
        # recreated; otherwise a leftover broken sites-enabled symlink makes
        # nginx -T fail before the installer can repair its own missing file.
        if config_existed:
            _check_server_name_conflict(host)
            if certificate_source == "letsencrypt":
                _check_server_name_conflict(host, listen_port=80)
        atomic_write_text(CONFIG_FILE, new_config, 0o644, preserve_metadata=config_existed)
        if not ENABLED_FILE.is_symlink():
            if temp_link.exists() or temp_link.is_symlink():
                raise RuntimeError("Temporary Nginx symlink path already exists")
            temp_link.symlink_to(CONFIG_FILE)
            os.replace(temp_link, ENABLED_FILE)
        if not config_existed:
            _check_server_name_conflict(host)
            if certificate_source == "letsencrypt":
                _check_server_name_conflict(host, listen_port=80)
        run_command([NGINX, "-t"], timeout=30, capture_output=True)
        run_command([SYSTEMCTL, "reload", "nginx"], timeout=30, capture_output=True)
        if check_public_health:
            run_command([
                CURL, "--noproxy", "*", "--fail", "--silent", "--show-error",
                "--output", "/dev/null", "--max-time", "15",
                "--connect-to", f"{host}:443:127.0.0.1:443",
                f"https://{host}{ui_path}login",
            ], timeout=20, capture_output=True)
    except Exception as exc:
        try:
            temp_link.unlink(missing_ok=True)
            if previous_config is not None:
                atomic_write_text(CONFIG_FILE, previous_config.decode("utf-8"), 0o644)
            elif not config_existed:
                CONFIG_FILE.unlink(missing_ok=True)
            if previous_link is not None:
                if ENABLED_FILE.is_symlink():
                    ENABLED_FILE.unlink()
                ENABLED_FILE.symlink_to(previous_link)
            elif not link_existed:
                ENABLED_FILE.unlink(missing_ok=True)
            test = subprocess.run([NGINX, "-t"], check=False, capture_output=True, text=True)
            if test.returncode == 0:
                subprocess.run([SYSTEMCTL, "reload", "nginx"], check=False, capture_output=True, text=True, timeout=30)
        except Exception as rollback_exc:
            raise RuntimeError(f"Nginx vhost update failed ({exc}); rollback also failed ({rollback_exc})") from rollback_exc
        raise RuntimeError(f"Nginx vhost update failed; previous managed configuration was restored: {exc}") from exc
    return str(CONFIG_FILE), str(ENABLED_FILE)


def remove_nginx_vhost(state: dict) -> None:
    """Remove only a vhost whose content and symlink still match saved state."""
    if state.get("nginx_config_file") != str(CONFIG_FILE) or state.get("nginx_enabled_file") != str(ENABLED_FILE):
        raise RuntimeError("Saved Nginx ownership metadata does not match the dedicated managed paths")
    expected = _expected_old_config(state)
    if CONFIG_FILE.is_symlink() or not CONFIG_FILE.is_file() or CONFIG_FILE.read_text(encoding="utf-8") != expected:
        raise RuntimeError("Managed Nginx configuration is missing or was modified manually; refusing removal")
    if not ENABLED_FILE.is_symlink() or ENABLED_FILE.resolve(strict=True) != CONFIG_FILE:
        raise RuntimeError("Managed Nginx enabled symlink is missing or unsafe; refusing removal")
    content = CONFIG_FILE.read_bytes()
    link = os.readlink(ENABLED_FILE)
    try:
        ENABLED_FILE.unlink()
        CONFIG_FILE.unlink()
        run_command([NGINX, "-t"], timeout=30, capture_output=True)
        run_command([SYSTEMCTL, "reload", "nginx"], timeout=30, capture_output=True)
    except Exception as exc:
        atomic_write_text(CONFIG_FILE, content.decode("utf-8"), 0o644)
        if not ENABLED_FILE.exists() and not ENABLED_FILE.is_symlink():
            ENABLED_FILE.symlink_to(link)
        test = subprocess.run([NGINX, "-t"], check=False, capture_output=True, text=True)
        if test.returncode == 0:
            subprocess.run([SYSTEMCTL, "reload", "nginx"], check=False, capture_output=True, text=True, timeout=30)
        raise RuntimeError(f"Could not remove managed Nginx vhost safely; it was restored: {exc}") from exc
