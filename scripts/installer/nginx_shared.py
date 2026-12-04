#!/usr/bin/env python3
"""Safe integration of the generator into an existing Nginx HTTPS server."""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .commands import run_command

NGINX = "/usr/sbin/nginx"
SYSTEMCTL = "/usr/bin/systemctl"
OPENSSL = "/usr/bin/openssl"
CURL = "/usr/bin/curl"
NGINX_MANAGED_DIR = Path("/etc/nginx/mihomo-sub-generator")
ROUTE_FILE = NGINX_MANAGED_DIR / "route.conf"
BACKUP_FILE = Path("/etc/mihomo-sub-generator/nginx-server.conf.backup")
MARKER = "# Added by mihomo-sub-generator; preserve this managed include."


@dataclass(frozen=True)
class Token:
    value: str
    start: int
    end: int


@dataclass(frozen=True)
class ServerBlock:
    source: Path
    text: str
    start: int
    end: int
    directives: tuple[tuple[str, ...], ...]


def _tokens(text: str) -> list[Token]:
    result: list[Token] = []
    i = 0
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        if text[i] == "#":
            newline = text.find("\n", i)
            i = len(text) if newline < 0 else newline + 1
            continue
        start = i
        if text[i] in "{};":
            i += 1
            result.append(Token(text[start:i], start, i))
            continue
        if text[i] in {"'", '"'}:
            quote = text[i]
            i += 1
            while i < len(text):
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            else:
                raise RuntimeError("Unterminated quoted string in Nginx configuration")
            result.append(Token(text[start + 1:i - 1], start, i))
            continue
        while i < len(text) and not text[i].isspace() and text[i] not in "{};#":
            i += 1
        if i == start:
            raise RuntimeError("Unsupported token in Nginx configuration")
        result.append(Token(text[start:i], start, i))
    return result


def _server_blocks(source: Path, text: str) -> list[ServerBlock]:
    tokens = _tokens(text)
    blocks: list[ServerBlock] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.value == "server" and i + 1 < len(tokens) and tokens[i + 1].value == "{":
            open_index = i + 1
            level = 1
            j = open_index + 1
            while j < len(tokens) and level:
                if tokens[j].value == "{":
                    level += 1
                elif tokens[j].value == "}":
                    level -= 1
                j += 1
            if level:
                raise RuntimeError(f"Unclosed server block in {source}")
            close_index = j - 1
            directives: list[tuple[str, ...]] = []
            cursor = open_index + 1
            nested = 0
            current: list[str] = []
            while cursor < close_index:
                value = tokens[cursor].value
                if value == "{" and nested == 0:
                    if current:
                        directives.append(tuple(current))
                    current = []
                    nested += 1
                    cursor += 1
                    continue
                elif value == "{":
                    nested += 1
                elif value == "}":
                    nested -= 1
                elif value == ";" and nested == 0:
                    if current:
                        directives.append(tuple(current))
                    current = []
                    cursor += 1
                    continue
                if nested == 0:
                    current.append(value)
                cursor += 1
            blocks.append(ServerBlock(
                source=source,
                text=text,
                start=tokens[i].start,
                end=tokens[close_index].start,
                directives=tuple(directives),
            ))
            i = j
            continue
        i += 1
    return blocks


def _config_sources(dump: str) -> list[tuple[Path, str]]:
    marker = re.compile(r"(?m)^# configuration file (.+):\s*$")
    matches = list(marker.finditer(dump))
    sources: list[tuple[Path, str]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(dump)
        path_text = match.group(1).strip()
        try:
            path = Path(path_text).resolve(strict=True)
        except (OSError, ValueError):
            continue
        section = dump[match.end():end]
        if section.startswith("\n"):
            section = section[1:]
        sources.append((path, section))
    return sources


def _listen_is_https(values: tuple[str, ...], require_default: bool) -> bool:
    if not values or values[0] != "listen":
        return False
    endpoint = values[1] if len(values) > 1 else ""
    if not (endpoint == "443" or endpoint.endswith(":443")):
        return False
    options = {value.lower() for value in values[2:]}
    return "ssl" in options and (not require_default or "default_server" in options)


def _candidate(block: ServerBlock, mode: str, host: str) -> bool:
    listens = [d for d in block.directives if d and d[0] == "listen"]
    names = [name.lower() for d in block.directives if d and d[0] == "server_name" for name in d[1:]]
    if not names:
        return False
    if mode == "domain":
        return host.lower() in names and any(_listen_is_https(d, False) for d in listens)
    return any(_listen_is_https(d, True) for d in listens)


def _verify_certificate(block: ServerBlock, mode: str, host: str) -> None:
    certificates = [d[1] for d in block.directives if len(d) == 2 and d[0] == "ssl_certificate"]
    if len(certificates) != 1 or not certificates[0].startswith("/"):
        raise RuntimeError("The selected HTTPS server must define one absolute ssl_certificate path")
    cert = certificates[0]
    if "$" in cert or not Path(cert).is_file():
        raise RuntimeError("The selected HTTPS server certificate cannot be inspected safely")
    try:
        subprocess.run(
            [OPENSSL, "x509", "-in", cert, "-noout", "-checkend", "0"],
            check=True, capture_output=True, text=True, timeout=15,
        )
        result = subprocess.run(
            [OPENSSL, "x509", "-in", cert, "-noout", "-ext", "subjectAltName"],
            check=True, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("The existing HTTPS certificate is expired or cannot be inspected") from exc
    expected = f"DNS:{host}" if mode == "domain" else f"IP Address:{host}"
    san_entries = re.findall(r"(?:DNS|IP Address):[^,\s]+", result.stdout)
    if expected not in san_entries:
        raise RuntimeError(f"The existing HTTPS certificate does not contain an exact {expected} SAN")


def _check_path_conflict(block: ServerBlock, ui_path: str) -> None:
    base = ui_path.rstrip("/")
    for directive in block.directives:
        if not directive or directive[0] != "location":
            continue
        location = directive[-1] if len(directive) > 1 else ""
        if location in {base, ui_path} or (
            location not in {"/", ""} and location.startswith("/")
            and (location.startswith(ui_path) or ui_path.startswith(location.rstrip("/") + "/"))
        ):
            raise RuntimeError("The generated secret path conflicts with an existing Nginx location")


def _atomic_write(
    path: Path,
    data: str,
    mode: int = 0o644,
    *,
    uid: int | None = None,
    gid: int | None = None,
) -> None:
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        if path.exists():
            shutil.copystat(path, temporary)
        if uid is not None and gid is not None:
            os.fchown(fd, uid, gid)
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(data)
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


def _route_config(port: int, ui_path: str) -> str:
    base = ui_path.rstrip("/")
    return f"""{MARKER}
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
"""


def configure_nginx_route(mode: str, host: str, port: int, ui_path: str) -> tuple[str, str]:
    """Add one managed location include to an existing matching HTTPS server.

    No vhost, certificate, listener, redirect, firewall rule, or other location
    is created or replaced. Any ambiguity causes a refusal before modification.
    """
    if mode not in {"domain", "ip"}:
        raise ValueError("Access mode must be domain or ip")
    if mode == "ip":
        host = str(ipaddress.IPv4Address(host))
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise ValueError("Invalid loopback application port")
    if not re.fullmatch(r"/[A-Za-z0-9_-]{24,64}/", ui_path):
        raise ValueError("Invalid administrative UI path")
    if not Path(NGINX).is_file():
        alternatives = [name for name in ("apache2", "httpd", "caddy") if shutil.which(name)]
        if alternatives:
            detected = ", ".join(alternatives)
            raise RuntimeError(
                f"Detected {detected}; automatic integration currently supports Nginx only"
            )
        raise RuntimeError("Nginx is not installed; automatic integration supports Nginx only")
    if not Path(SYSTEMCTL).is_file():
        raise RuntimeError("systemd is unavailable; automatic Nginx integration is not supported")
    active = subprocess.run([SYSTEMCTL, "is-active", "--quiet", "nginx"], check=False).returncode == 0
    if not active:
        raise RuntimeError("Nginx is not active; automatic integration will not start or enable it")
    try:
        result = run_command([NGINX, "-T"], timeout=30, capture_output=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Unable to inspect the complete Nginx configuration") from exc
    stdout_dump = result.stdout or ""
    stderr_dump = result.stderr or ""
    dump = stdout_dump if stdout_dump.count("# configuration file ") >= stderr_dump.count("# configuration file ") else stderr_dump
    if "# configuration file " not in dump:
        raise RuntimeError("nginx -T did not expose source-file markers; refusing to guess the configuration file")
    candidates: list[ServerBlock] = []
    for source, section in _config_sources(dump):
        if not source.is_file():
            continue
        for block in _server_blocks(source, section):
            if _candidate(block, mode, host):
                candidates.append(block)
    if not candidates:
        raise RuntimeError(
            f"No compatible existing HTTPS server block was found for {mode} target {host}. "
            "Because Nginx is already installed, automatic integration reuses an existing "
            "certificate and will not issue or replace TLS certificates or create a new "
            "virtual host. Configure HTTPS for this target first, then retry, or choose Skip. "
            "No Nginx configuration was changed."
        )
    if len(candidates) > 1:
        raise RuntimeError(
            f"Found {len(candidates)} matching HTTPS server blocks for {mode} target {host}; "
            "cannot choose one safely. No Nginx configuration was changed."
        )
    block = candidates[0]
    try:
        actual = block.source.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError("Cannot read the selected Nginx configuration file") from exc
    if (
        actual[:block.end] != block.text[:block.end]
        or actual[block.end:].rstrip() != block.text[block.end:].rstrip()
    ):
        raise RuntimeError("Nginx source file differs from nginx -T output; refusing an unsafe edit")
    _verify_certificate(block, mode, host)
    _check_path_conflict(block, ui_path)

    if NGINX_MANAGED_DIR.exists() or NGINX_MANAGED_DIR.is_symlink():
        raise RuntimeError(f"Managed Nginx directory already exists: {NGINX_MANAGED_DIR}")
    if BACKUP_FILE.exists() or BACKUP_FILE.is_symlink():
        raise RuntimeError(f"Nginx backup path already exists: {BACKUP_FILE}")
    backup_created = False
    route_created = False
    server_modified = False
    was_active = True
    try:
        NGINX_MANAGED_DIR.mkdir(mode=0o755, parents=False, exist_ok=False)
        _atomic_write(ROUTE_FILE, _route_config(port, ui_path))
        route_created = True
        shutil.copy2(block.source, BACKUP_FILE)
        backup_created = True
        insertion = f"\n    {MARKER}\n    include {ROUTE_FILE};\n"
        updated = actual[:block.end] + insertion + actual[block.end:]
        metadata = block.source.stat()
        _atomic_write(
            block.source, updated, stat_mode(block.source),
            uid=metadata.st_uid, gid=metadata.st_gid,
        )
        server_modified = True
        run_command([NGINX, "-t"], timeout=30, capture_output=True)
        run_command([SYSTEMCTL, "reload", "nginx"], timeout=30, capture_output=True)
        run_command([
            CURL, "--noproxy", "*", "--fail", "--silent", "--show-error",
            "--output", "/dev/null", "--max-time", "15",
            "--connect-to", f"{host}:443:127.0.0.1:443",
            f"https://{host}{ui_path}login",
        ], timeout=20, capture_output=True)
    except Exception as exc:
        if server_modified and backup_created:
            shutil.copy2(BACKUP_FILE, block.source)
        if route_created:
            ROUTE_FILE.unlink(missing_ok=True)
        if NGINX_MANAGED_DIR.exists():
            shutil.rmtree(NGINX_MANAGED_DIR, ignore_errors=True)
        if backup_created:
            BACKUP_FILE.unlink(missing_ok=True)
        if server_modified:
            test = subprocess.run([NGINX, "-t"], check=False, capture_output=True, text=True)
            if test.returncode == 0 and was_active:
                subprocess.run([SYSTEMCTL, "reload", "nginx"], check=False, capture_output=True, text=True)
        raise RuntimeError(f"Automatic Nginx integration failed and was rolled back: {exc}") from exc
    return str(block.source), str(ROUTE_FILE)



def rollback_nginx_route(server_file: str, include_file: str, port: int, ui_path: str) -> None:
    """Remove our route only when the managed files still exactly match installation."""
    server = Path(server_file)
    include = Path(include_file)
    nginx_root = Path("/etc/nginx").resolve()
    try:
        server_resolved = server.resolve(strict=True)
        server_resolved.relative_to(nginx_root)
    except (OSError, ValueError) as exc:
        raise RuntimeError("The recorded Nginx server file is outside /etc/nginx or cannot be resolved") from exc
    if (include != ROUTE_FILE or not BACKUP_FILE.is_file() or not server.is_file()
            or not include.is_file() or server.is_symlink() or include.is_symlink()
            or ROUTE_FILE.parent.is_symlink() or BACKUP_FILE.is_symlink()):
        raise RuntimeError("Managed Nginx backup or include is missing or unsafe; refusing an unsafe rollback")
    current = server.read_text(encoding="utf-8")
    original = BACKUP_FILE.read_text(encoding="utf-8")
    insertion = f"\n    {MARKER}\n    include {ROUTE_FILE};\n"
    if current.count(insertion) != 1 or current.replace(insertion, "", 1) != original:
        raise RuntimeError("The Nginx server file has changed since installation; refusing to overwrite manual edits")
    if include.read_text(encoding="utf-8") != _route_config(port, ui_path):
        raise RuntimeError("The managed Nginx route file was changed manually; refusing to remove it")
    metadata = server.stat()
    _atomic_write(
        server, original, stat_mode(server),
        uid=metadata.st_uid, gid=metadata.st_gid,
    )
    try:
        run_command([NGINX, "-t"], timeout=30, capture_output=True)
        run_command([SYSTEMCTL, "reload", "nginx"], timeout=30, capture_output=True)
    except Exception as exc:
        # Keep the route and backup intact if restoring the old server file
        # cannot be validated or reloaded. The caller must abort removal.
        _atomic_write(
            server, current, stat_mode(server),
            uid=metadata.st_uid, gid=metadata.st_gid,
        )
        test = subprocess.run([NGINX, "-t"], check=False, capture_output=True, text=True)
        if test.returncode == 0:
            subprocess.run([SYSTEMCTL, "reload", "nginx"], check=False,
                           capture_output=True, text=True, timeout=30)
        raise RuntimeError(f"Could not safely restore the original Nginx configuration: {exc}") from exc
    include.unlink()
    NGINX_MANAGED_DIR.rmdir()
    BACKUP_FILE.unlink()


def stat_mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def update_nginx_route(
    server_file: str, include_file: str, old_port: int, old_ui_path: str,
    new_port: int, new_ui_path: str, host: str, *, check_public_health: bool = True,
) -> None:
    """Atomically update only this installer's existing route include."""
    server = Path(server_file)
    include = Path(include_file)
    nginx_root = Path("/etc/nginx").resolve()
    try:
        server.resolve(strict=True).relative_to(nginx_root)
    except (OSError, ValueError) as exc:
        raise RuntimeError("The recorded Nginx server file is outside /etc/nginx or cannot be resolved") from exc
    if (include != ROUTE_FILE or not server.is_file() or server.is_symlink()
            or not include.is_file() or include.is_symlink()
            or ROUTE_FILE.parent.is_symlink() or not BACKUP_FILE.is_file()
            or BACKUP_FILE.is_symlink()):
        raise RuntimeError("Managed Nginx files are missing or unsafe; refusing route update")
    insertion = f"\n    {MARKER}\n    include {ROUTE_FILE};\n"
    original = BACKUP_FILE.read_text(encoding="utf-8")
    current_server = server.read_text(encoding="utf-8")
    if current_server.count(insertion) != 1 or current_server.replace(insertion, "", 1) != original:
        raise RuntimeError("The Nginx server file has changed since installation; refusing to overwrite manual edits")
    old_config = _route_config(old_port, old_ui_path)
    if include.read_text(encoding="utf-8") != old_config:
        raise RuntimeError("The managed Nginx route file was changed manually; refusing to update it")
    blocks = _server_blocks(server, current_server)
    managed_blocks = [
        block for block in blocks
        if ("include", str(ROUTE_FILE)) in block.directives
    ]
    if len(managed_blocks) != 1:
        raise RuntimeError("Could not identify exactly one installer-managed Nginx server block")
    _check_path_conflict(managed_blocks[0], new_ui_path)
    if not re.fullmatch(r"/[A-Za-z0-9_-]{24,64}/", new_ui_path):
        raise ValueError("Invalid administrative UI path")
    if not isinstance(new_port, int) or isinstance(new_port, bool) or not 1024 <= new_port <= 65535:
        raise ValueError("Invalid loopback application port")
    metadata = include.stat()
    _atomic_write(include, _route_config(new_port, new_ui_path), stat_mode(include),
                  uid=metadata.st_uid, gid=metadata.st_gid)
    try:
        run_command([NGINX, "-t"], timeout=30, capture_output=True)
        run_command([SYSTEMCTL, "reload", "nginx"], timeout=30, capture_output=True)
        if check_public_health:
            run_command([
                CURL, "--noproxy", "*", "--fail", "--silent", "--show-error",
                "--output", "/dev/null", "--max-time", "15",
                "--connect-to", f"{host}:443:127.0.0.1:443",
                f"https://{host}{new_ui_path}login",
            ], timeout=20, capture_output=True)
    
    except Exception as exc:
        try:
            _atomic_write(include, old_config, stat_mode(include),
                          uid=metadata.st_uid, gid=metadata.st_gid)
            run_command([NGINX, "-t"], timeout=30, capture_output=True)
            run_command([SYSTEMCTL, "reload", "nginx"], timeout=30, capture_output=True)
        except Exception as rollback_exc:
            raise RuntimeError(
                f"Nginx route update failed ({exc}); restoring the previous route also failed ({rollback_exc})"
            ) from rollback_exc
        raise RuntimeError(f"Nginx route update failed; the previous route was restored: {exc}") from exc
