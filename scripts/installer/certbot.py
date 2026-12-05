#!/usr/bin/env python3
"""Safe Let's Encrypt certificate acquisition for the installer-owned Nginx route."""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

from .nginx_shared import NGINX, SYSTEMCTL, _config_sources, _server_blocks
from .nginx_domain import validate_domain
from .nginx_ip import validate_ipv4
from .file_ops import atomic_write_text

WEBROOT = Path("/var/lib/letsencrypt")
ACME_CONFIG = Path("/etc/nginx/sites-available/mihomo-sub-generator-acme.conf")
ACME_ENABLED = Path("/etc/nginx/sites-enabled/mihomo-sub-generator-acme.conf")
CERTBOT_MIN_IP = (5, 4, 0)


def parse_version(output: str) -> tuple[int, int, int] | None:
    match = re.search(r"(?<!\d)(\d+)\.(\d+)(?:\.(\d+))?", output)
    return tuple(int(part or 0) for part in match.groups()) if match else None


def certificate_name(mode: str, host: str) -> str:
    if mode not in {"ip", "domain"}:
        raise ValueError("Access mode must be ip or domain")
    digest = hashlib.sha256(f"{mode}:{host}".encode("utf-8")).hexdigest()[:12]
    return f"mihomo-sub-generator-{digest}"


def _run(args: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess:
    result = subprocess.run(args, check=False, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        if len(detail) > 2000:
            detail = detail[-2000:]
        raise RuntimeError(
            f"Command {args[0]!r} failed with exit code {result.returncode}"
            + (f": {detail}" if detail else "")
        )
    return result


def certbot_path() -> str | None:
    snap = Path("/snap/bin/certbot")
    if snap.is_file():
        return str(snap)
    return shutil.which("certbot")


def _ensure_snapd() -> str:
    snap = shutil.which("snap") or ("/usr/bin/snap" if Path("/usr/bin/snap").is_file() else None)
    if snap:
        return snap
    answer = input("snapd is missing. Install snapd using APT? [Y/n] (Enter = yes): ").strip().casefold()
    if answer in {"n", "no"}:
        raise RuntimeError("snapd installation was declined")
    _run(["/usr/bin/apt-get", "update"], timeout=900)
    _run(["/usr/bin/apt-get", "install", "-y", "snapd"], timeout=900)
    _run([SYSTEMCTL, "enable", "--now", "snapd.socket"], timeout=120)
    snap = shutil.which("snap") or ("/usr/bin/snap" if Path("/usr/bin/snap").is_file() else None)
    if not snap:
        raise RuntimeError("snapd was installed but the snap command is not yet available; reboot or repair snapd, then retry")
    return snap


def _install_snap_certbot(*, refresh: bool = False) -> str:
    snap = _ensure_snapd()
    if refresh and Path("/snap/bin/certbot").is_file():
        _run([snap, "refresh", "certbot"], timeout=900)
    else:
        _run([snap, "install", "certbot", "--classic"], timeout=900)
    current = certbot_path()
    if not current:
        raise RuntimeError("Certbot installation completed but its executable was not found")
    return current


def _install_apt_certbot() -> str:
    apt_get = shutil.which("apt-get") or ("/usr/bin/apt-get" if Path("/usr/bin/apt-get").is_file() else None)
    if not apt_get:
        raise RuntimeError("APT is unavailable; install Certbot manually or choose Snap")
    _run([apt_get, "update"], timeout=900)
    _run([apt_get, "install", "-y", "certbot"], timeout=900)
    current = certbot_path()
    if not current:
        raise RuntimeError("APT installed Certbot but its executable was not found")
    return current


def _install_certbot() -> str:
    current = certbot_path()
    if current:
        return current

    print("\nCertbot is not installed. It is required to obtain and renew a Let's Encrypt certificate.")
    print("Choose how to install Certbot:")
    print("  [a] APT package (recommended; suitable for domain certificates)")
    print("  [s] Official Snap package")
    answer = input("Install using APT or Snap? [A/s] (Enter = APT): ").strip().casefold()
    if answer in {"s", "snap"}:
        return _install_snap_certbot()
    if answer in {"", "a", "apt"}:
        return _install_apt_certbot()
    raise RuntimeError("Unknown Certbot installation method; choose APT or Snap")


def ensure_certbot(mode: str) -> tuple[str, tuple[int, int, int]]:
    executable = _install_certbot()
    try:
        result = _run([executable, "--version"], timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Could not determine the installed Certbot version") from exc
    version = parse_version((result.stdout or "") + " " + (result.stderr or ""))
    if version is None:
        raise RuntimeError("Could not parse the installed Certbot version")
    if mode == "ip" and version < CERTBOT_MIN_IP:
        print(f"Installed Certbot {'.'.join(map(str, version))} does not support IP certificates.")
        answer = input("Install or update the Snap Certbot package to 5.4.0 or newer? [Y/n] (Enter = yes): ").strip().casefold()
        if answer in {"n", "no"}:
            raise RuntimeError("IP certificates require Certbot 5.4.0 or newer")
        executable = _install_snap_certbot(refresh=True)
        result = _run([executable, "--version"], timeout=20)
        version = parse_version((result.stdout or "") + " " + (result.stderr or ""))
        if version is None or version < CERTBOT_MIN_IP:
            raise RuntimeError("The Snap Certbot package is still older than 5.4.0; IP certificate issuance is unavailable")
    return executable, version


def _check_port_80_listener() -> None:
    """Reject a non-Nginx listener; never stop another web server to free port 80."""
    result = subprocess.run(
        ["/usr/bin/ss", "-H", "-ltnp", "sport", "=", ":80"],
        check=False, capture_output=True, text=True, timeout=15,
    )
    if result.returncode != 0:
        raise RuntimeError("Could not inspect TCP port 80 with ss; refusing to alter web-server configuration")
    output = result.stdout.strip()
    processes = re.findall(r'users:\(\("([^"]+)"', output)
    if output and (not processes or any(name != "nginx" for name in processes)):
        raise RuntimeError(
            "TCP port 80 is already occupied by a process other than Nginx, or its owner cannot be verified. "
            "The installer will not stop or reconfigure that service."
        )


def _check_http_name_conflict(host: str) -> None:
    result = subprocess.run([NGINX, "-T"], check=False, capture_output=True, text=True, timeout=30)
    dump = result.stdout or result.stderr or ""
    if result.returncode != 0 or "# configuration file " not in dump:
        raise RuntimeError("Cannot safely inspect the active Nginx configuration for HTTP-01 conflicts")
    normalized = host.lower()
    for source, section in _config_sources(dump):
        if source.resolve() in {ACME_CONFIG, Path("/etc/nginx/sites-available/mihomo-sub-generator.conf")}:
            continue
        if not source.is_file():
            continue
        for block in _server_blocks(source, section):
            listens = [d for d in block.directives if d and d[0] == "listen"]
            if not any(d and d[0] == "listen" and any(
                (token == "80" or token == "*:80" or (token.endswith(":80") and (token[0].isdigit() or token.startswith("["))))
                for token in d[1:]
            ) for d in listens):
                continue
            names = [name.lower() for d in block.directives if d and d[0] == "server_name" for name in d[1:]]
            for name in names:
                matches = name == normalized or name == f".{normalized}"
                matches = matches or (name.startswith("*.") and normalized.endswith(name[1:]))
                matches = matches or (name.startswith(".") and normalized.endswith(name))
                if name.startswith("~"):
                    pattern = name[2:] if name.startswith("~*") else name[1:]
                    try:
                        matches = matches or re.search(pattern, normalized, re.IGNORECASE) is not None
                    except re.error as exc:
                        raise RuntimeError(f"Cannot safely evaluate an HTTP server_name regex in {source}") from exc
                if matches:
                    raise RuntimeError(
                        f"Another HTTP server block already claims {host} ({source}). "
                        "The installer will not edit that virtual host; resolve the conflict first."
                    )


def _render_acme_vhost(host: str) -> str:
    return f"""# Managed temporarily by mihomo-sub-generator for ACME HTTP-01.
server {{
    listen 80;
    listen [::]:80;
    server_name {host};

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


def _apply_temporary_http_vhost(host: str) -> None:
    if not Path(NGINX).is_file() or not Path(SYSTEMCTL).is_file():
        raise RuntimeError("Nginx and systemd are required for HTTP-01 certificate issuance")
    if subprocess.run([SYSTEMCTL, "is-active", "--quiet", "nginx"], check=False).returncode:
        raise RuntimeError("Nginx must be active before certificate issuance")
    _check_port_80_listener()
    _check_http_name_conflict(host)
    for directory in (ACME_CONFIG.parent, ACME_ENABLED.parent):
        if directory.is_symlink() or not directory.is_dir():
            raise RuntimeError(f"Unsafe Nginx configuration directory: {directory}")
    if ACME_CONFIG.exists() or ACME_CONFIG.is_symlink() or ACME_ENABLED.exists() or ACME_ENABLED.is_symlink():
        raise RuntimeError("The temporary ACME Nginx path is already occupied; refusing to overwrite it")

    challenge = WEBROOT / ".well-known" / "acme-challenge"
    for directory in (WEBROOT, WEBROOT / ".well-known", challenge):
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise RuntimeError(f"ACME webroot path is unsafe: {directory}")
        directory.mkdir(mode=0o755, parents=True, exist_ok=True)
    content = _render_acme_vhost(host)
    try:
        atomic_write_text(ACME_CONFIG, content, 0o644)
        ACME_ENABLED.symlink_to(ACME_CONFIG)
        _run([NGINX, "-t"], timeout=30)
        _run([SYSTEMCTL, "reload", "nginx"], timeout=30)
    except Exception:
        if ACME_ENABLED.is_symlink() and ACME_ENABLED.resolve(strict=False) == ACME_CONFIG:
            ACME_ENABLED.unlink()
        if ACME_CONFIG.is_file() and not ACME_CONFIG.is_symlink() and ACME_CONFIG.read_text(encoding="utf-8") == content:
            ACME_CONFIG.unlink()
        check = subprocess.run([NGINX, "-t"], check=False, capture_output=True, text=True, timeout=30)
        if check.returncode == 0:
            subprocess.run([SYSTEMCTL, "reload", "nginx"], check=False, capture_output=True, text=True, timeout=30)
        raise


def _remove_temporary_http_vhost(host: str) -> None:
    if not ACME_CONFIG.exists() and not ACME_CONFIG.is_symlink():
        if ACME_ENABLED.exists() or ACME_ENABLED.is_symlink():
            raise RuntimeError("Temporary ACME enabled symlink exists without its configuration; refusing to alter it")
        return
    content = _render_acme_vhost(host)
    if ACME_CONFIG.is_symlink() or ACME_CONFIG.read_text(encoding="utf-8") != content:
        raise RuntimeError("Temporary ACME Nginx configuration was changed manually; refusing to remove it")
    if ACME_ENABLED.is_symlink():
        if ACME_ENABLED.resolve(strict=False) != ACME_CONFIG:
            raise RuntimeError("Temporary ACME Nginx symlink points elsewhere; refusing to remove it")
    elif ACME_ENABLED.exists():
        raise RuntimeError("Temporary ACME enabled path was replaced; refusing to remove it")

    ACME_CONFIG.unlink()
    if ACME_ENABLED.is_symlink():
        ACME_ENABLED.unlink()
    try:
        _run([NGINX, "-t"], timeout=30)
        _run([SYSTEMCTL, "reload", "nginx"], timeout=30)
    except Exception as exc:
        # Restore only the exact temporary paths we just removed.
        if not ACME_CONFIG.exists() and not ACME_CONFIG.is_symlink():
            atomic_write_text(ACME_CONFIG, content, 0o644)
        if not ACME_ENABLED.exists() and not ACME_ENABLED.is_symlink():
            ACME_ENABLED.symlink_to(ACME_CONFIG)
        check = subprocess.run([NGINX, "-t"], check=False, capture_output=True, text=True, timeout=30)
        if check.returncode == 0:
            subprocess.run([SYSTEMCTL, "reload", "nginx"], check=False, capture_output=True, text=True, timeout=30)
        raise RuntimeError(f"Could not remove temporary ACME Nginx configuration; it was restored: {exc}") from exc


def _existing_valid_certificate(mode: str, host: str, cert_name: str) -> tuple[str, str] | None:
    live = Path("/etc/letsencrypt/live") / cert_name
    certificate, key = live / "fullchain.pem", live / "privkey.pem"
    if not certificate.is_file() or not key.is_file():
        return None
    try:
        _run(["/usr/bin/openssl", "x509", "-in", str(certificate), "-noout", "-checkend", "86400"], timeout=15)
        result = _run(["/usr/bin/openssl", "x509", "-in", str(certificate), "-noout", "-ext", "subjectAltName"], timeout=15)
    except (OSError, subprocess.SubprocessError, RuntimeError):
        return None
    expected = f"IP Address:{host}" if mode == "ip" else f"DNS:{host}"
    if expected not in re.findall(r"(?:DNS|IP Address):[^,\s]+", result.stdout):
        return None
    return str(certificate), str(key)


def obtain_certificate(mode: str, host: str) -> tuple[str, str, str]:
    """Obtain/reuse a certificate; return full-chain path, key path and Certbot name."""
    if mode == "ip":
        host = validate_ipv4(host)
    else:
        host = validate_domain(host)
    cert_name = certificate_name(mode, host)
    executable, _version = ensure_certbot(mode)
    existing = _existing_valid_certificate(mode, host, cert_name)
    if existing:
        print(f"Reusing the existing valid Let's Encrypt certificate: {cert_name}")
        return existing[0], existing[1], cert_name

    _apply_temporary_http_vhost(host)
    try:
        command = [
            executable, "certonly", "--non-interactive", "--agree-tos",
            "--register-unsafely-without-email", "--webroot", "--webroot-path", str(WEBROOT),
            "--cert-name", cert_name,
            "--deploy-hook", "systemctl reload nginx",
        ]
        if mode == "domain":
            command.extend(["-d", host])
        else:
            command.extend(["--ip-address", host, "--preferred-profile", "shortlived"])
        _run(command, timeout=300)
    finally:
        _remove_temporary_http_vhost(host)

    certificate = Path("/etc/letsencrypt/live") / cert_name / "fullchain.pem"
    key = Path("/etc/letsencrypt/live") / cert_name / "privkey.pem"
    if not certificate.is_file() or not key.is_file():
        raise RuntimeError("Certbot reported success but the expected certificate files are missing")
    if not _existing_valid_certificate(mode, host, cert_name):
        raise RuntimeError("The issued certificate failed its expiry or SAN validation")
    return str(certificate), str(key), cert_name



def renew_certificate(cert_name: str) -> None:
    """Ask Certbot to renew one certificate only when it is due; never force renewal."""
    if not re.fullmatch(r"mihomo-sub-generator-[a-f0-9]{12}", cert_name):
        raise ValueError("Invalid managed Certbot certificate name")
    executable = certbot_path()
    if not executable:
        raise RuntimeError("Certbot is missing; the managed Let's Encrypt certificate cannot be renewed")
    _run([executable, "renew", "--cert-name", cert_name, "--non-interactive"], timeout=300)


def ensure_renewal_timer() -> str:
    """Ensure one existing package-provided renewal timer is enabled and active."""
    timers = ("snap.certbot.renew.timer", "certbot.timer")
    for timer in timers:
        active = subprocess.run(
            [SYSTEMCTL, "is-active", "--quiet", timer], check=False, capture_output=True, timeout=10,
        )
        enabled = subprocess.run(
            [SYSTEMCTL, "is-enabled", timer], check=False, capture_output=True, text=True, timeout=10,
        )
        if active.returncode == 0 and enabled.returncode == 0:
            return timer

    available = []
    for timer in timers:
        result = subprocess.run(
            [SYSTEMCTL, "cat", timer], check=False, capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0:
            available.append(timer)

    if not available:
        raise RuntimeError("Certbot is installed, but no supported automatic renewal timer unit was found")

    timer = available[0]
    answer = input(f"Certbot renewal timer {timer} is not active. Enable it now? [Y/n] (Enter = yes): ").strip().casefold()
    if answer in {"n", "no"}:
        raise RuntimeError("Automatic certificate renewal was declined")
    _run([SYSTEMCTL, "enable", "--now", timer], timeout=30)
    active = subprocess.run(
        [SYSTEMCTL, "is-active", "--quiet", timer], check=False, capture_output=True, timeout=10,
    )
    enabled = subprocess.run(
        [SYSTEMCTL, "is-enabled", timer], check=False, capture_output=True, text=True, timeout=10,
    )
    if active.returncode != 0 or enabled.returncode != 0:
        raise RuntimeError(f"Could not enable and activate the Certbot renewal timer {timer}")
    return timer

def renewal_timer_status() -> tuple[bool, str]:
    """Check common package timers without enabling or duplicating them."""
    for timer in ("snap.certbot.renew.timer", "certbot.timer"):
        result = subprocess.run(
            [SYSTEMCTL, "is-enabled", timer], check=False, capture_output=True, text=True, timeout=10,
        )
        active = subprocess.run(
            [SYSTEMCTL, "is-active", timer], check=False, capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0 and active.returncode == 0:
            return True, timer
    return False, "No active Certbot renewal timer was detected"
