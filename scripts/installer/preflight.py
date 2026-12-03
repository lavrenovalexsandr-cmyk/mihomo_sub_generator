#!/usr/bin/env python3
"""Read-only host checks for the VPS installer.

This command intentionally makes no system changes. It is the first installer
milestone and is safe to run before any deployment is approved.
"""
from __future__ import annotations

import argparse
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    required: bool = True


def parse_os_release(content: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key.strip()] = value
    return values


def supported_architecture(machine: str) -> str | None:
    return {
        "x86_64": "amd64",
        "aarch64": "arm64",
    }.get(machine.lower())


def collect_checks(
    *,
    os_release_path: Path = Path("/etc/os-release"),
    root_path: Path = Path("/"),
    machine: str | None = None,
    command_exists: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    systemd_path: Path = Path("/run/systemd/system"),
) -> list[Check]:
    checks: list[Check] = []

    try:
        os_info = parse_os_release(os_release_path.read_text(encoding="utf-8"))
    except OSError:
        os_info = {}

    distro_ok = os_info.get("ID", "").lower() == "ubuntu" and os_info.get("VERSION_ID") == "24.04"
    checks.append(Check(
        "Operating system",
        distro_ok,
        f'{os_info.get("PRETTY_NAME", "Unknown")}; supported target: Ubuntu Server 24.04 LTS',
    ))

    arch = supported_architecture(machine or platform.machine())
    checks.append(Check(
        "Architecture",
        arch is not None,
        f'{machine or platform.machine()} ({arch or "unsupported"}); supported: amd64, arm64',
    ))

    python_ok = sys.version_info >= (3, 11)
    checks.append(Check(
        "Python",
        python_ok,
        f"{sys.version_info.major}.{sys.version_info.minor}; required: 3.11 or newer",
    ))

    for command in ("systemctl", "nginx", "openssl", "curl"):
        path = command_exists(command)
        checks.append(Check(command, path is not None, path or "not found"))

    has_systemd = systemd_path.exists() and command_exists("systemctl") is not None
    checks.append(Check(
        "systemd",
        has_systemd,
        "systemd runtime detected" if has_systemd else "systemd runtime not detected",
    ))

    nginx_path = command_exists("nginx")
    if nginx_path:
        try:
            result = run(
                [nginx_path, "-t"],
                check=False,
                capture_output=True,
                text=True,
                timeout=15,
            )
            nginx_ok = result.returncode == 0
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            nginx_detail = detail[-1] if detail else ("configuration test passed" if nginx_ok else "nginx -t failed")
        except (OSError, subprocess.SubprocessError) as exc:
            nginx_ok = False
            nginx_detail = f"could not run nginx -t: {exc.__class__.__name__}"
        checks.append(Check("Nginx configuration", nginx_ok, nginx_detail))
    else:
        checks.append(Check("Nginx configuration", False, "Nginx is not installed"))

    try:
        free_bytes = shutil.disk_usage(root_path).free
        free_gib = free_bytes / (1024 ** 3)
        enough_space = free_bytes >= 1024 ** 3
        checks.append(Check(
            "Free disk space",
            enough_space,
            f"{free_gib:.1f} GiB free; recommended minimum: 1 GiB",
        ))
    except OSError:
        checks.append(Check("Free disk space", False, "could not inspect filesystem space", required=False))

    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only VPS installer preflight checks")
    parser.add_argument("--check", action="store_true", help="run checks without changing the system")
    args = parser.parse_args()

    if not args.check:
        parser.error("this milestone only supports the read-only --check mode")

    checks = collect_checks()
    print("Mihomo Subscription Generator — VPS preflight")
    print("No files, packages, services, firewall rules, or Nginx settings will be changed.\n")

    for item in checks:
        status = "OK" if item.ok else ("WARN" if not item.required else "FAIL")
        print(f"[{status}] {item.name}: {item.detail}")

    failures = [item for item in checks if item.required and not item.ok]
    warnings = [item for item in checks if not item.required and not item.ok]
    print()
    if failures:
        print(f"Preflight failed: {len(failures)} required check(s) need attention.")
        return 1
    if warnings:
        print(f"Preflight completed with {len(warnings)} warning(s).")
    else:
        print("Preflight passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
