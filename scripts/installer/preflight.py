#!/usr/bin/env python3
"""Read-only host checks for the Mihomo Subscription Generator installer."""
from __future__ import annotations

import argparse
import ipaddress
import platform
import re
import shutil
import socket
import subprocess
import urllib.request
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
    """Parse the simple KEY=VALUE format used by os-release."""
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


def supported_distribution(os_info: dict[str, str]) -> bool:
    distro = os_info.get("ID", "").lower()
    version = os_info.get("VERSION_ID", "")
    return (distro == "ubuntu" and version == "24.04") or (distro == "debian" and version in {"12", "13"})


def supported_architecture(machine: str) -> str | None:
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(machine.lower())


def listening_tcp_ports(proc_net: Path = Path("/proc/net")) -> set[int] | None:
    """Return listening TCP ports from procfs, or None when unavailable."""
    ports: set[int] = set()
    found = False
    for table in (proc_net / "tcp", proc_net / "tcp6"):
        try:
            lines = table.read_text(encoding="ascii").splitlines()[1:]
        except OSError:
            continue
        found = True
        for line in lines:
            fields = line.split()
            if len(fields) > 3 and fields[3] == "0A":  # TCP_LISTEN
                try:
                    ports.add(int(fields[1].rsplit(":", 1)[1], 16))
                except (ValueError, IndexError):
                    continue
    return ports if found else None


def detect_public_ipv4(urlopen: Callable = urllib.request.urlopen) -> str | None:
    """Discover the VPS public IPv4 using small plain-text IP echo endpoints."""
    for url in ("https://api.ipify.org", "https://ipv4.icanhazip.com"):
        try:
            with urlopen(url, timeout=5) as response:
                value = response.read(64).decode("ascii").strip()
            address = ipaddress.ip_address(value)
            if isinstance(address, ipaddress.IPv4Address) and address.is_global:
                return str(address)
        except (OSError, UnicodeError, ValueError, TimeoutError):
            continue
    return None


def check_domain_matches_ip(
    domain: str,
    expected_ip: str,
    resolver: Callable = socket.getaddrinfo,
) -> Check:
    """Compare public DNS answers with the VPS public IPv4."""
    try:
        answers = resolver(domain, 443, type=socket.SOCK_STREAM)
    except OSError:
        return Check("Domain-to-VPS match", False, "DNS lookup failed during address comparison")
    addresses: set[str] = set()
    for item in answers:
        try:
            address = ipaddress.ip_address(item[4][0])
        except (ValueError, IndexError, TypeError):
            continue
        if address.is_global:
            addresses.add(str(address))
    ordered = sorted(addresses)
    matched = expected_ip in addresses
    detail = (
        f"VPS IPv4 {expected_ip} is present in DNS"
        if matched else
        f"VPS IPv4 {expected_ip} is not present in DNS; domain resolves to: {', '.join(ordered) or 'no public addresses'}"
    )
    return Check("Domain-to-VPS match", matched, detail, required=False)


def check_target(domain: str | None, ip: str | None, resolver: Callable = socket.getaddrinfo) -> Check | None:
    if domain and ip:
        return Check("Access target", False, "provide either --domain or --ip, not both")
    if ip:
        try:
            parsed = ipaddress.ip_address(ip)
        except ValueError:
            return Check("Access target", False, "invalid IP address")
        return Check("Access target", parsed.is_global,
                     f"{parsed} ({'global' if parsed.is_global else 'not a public global address'})")
    if domain:
        if len(domain) > 253 or not re.fullmatch(
            r"(?=.{1,253}\.?$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}\.?",
            domain,
        ):
            return Check("Access target", False, "invalid DNS domain syntax")
        try:
            answers = resolver(domain, 443, type=socket.SOCK_STREAM)
        except OSError:
            return Check("Access target DNS", False, "domain does not currently resolve")
        addresses = sorted({item[4][0] for item in answers})
        public_addresses = []
        for address in addresses:
            try:
                parsed = ipaddress.ip_address(address)
            except ValueError:
                continue
            if parsed.is_global:
                public_addresses.append(str(parsed))
        return Check(
            "Access target DNS",
            bool(public_addresses),
            f"resolves to public address(es): {', '.join(public_addresses)}"
            if public_addresses else "domain has no public A/AAAA address records",
        )
    return None



def detect_firewall(
    *,
    command_exists: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> Check:
    """Detect an active host firewall without changing its configuration."""
    detected_managers: list[str] = []
    observations: list[str] = []

    def inspect(command: str, args: list[str]) -> str | None:
        path = command_exists(command)
        if not path:
            return None
        try:
            result = run(
                [path, *args],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        if result.returncode != 0:
            return ""
        return (result.stdout or "") + "\n" + (result.stderr or "")

    ufw = inspect("ufw", ["status"])
    if ufw is not None:
        if re.search(r"(?im)^\s*status:\s*active\s*$", ufw):
            detected_managers.append("UFW")
        elif re.search(r"(?im)^\s*status:\s*inactive\s*$", ufw):
            observations.append("UFW is installed but inactive")

    firewalld = inspect("firewall-cmd", ["--state"])
    if firewalld is not None:
        if firewalld.strip().lower() == "running":
            detected_managers.append("firewalld")
        elif firewalld:
            observations.append("firewalld is not running")

    nft = inspect("nft", ["list", "ruleset"])
    if nft:
        lines = nft.splitlines()
        has_input_hook = any(
            re.search(r"\bhook\s+(input|forward)\b", line)
            for line in lines
        )
        has_restrictive_policy = any(
            re.search(r"\bpolicy\s+(drop|reject)\b", line, re.IGNORECASE)
            for line in lines
        )
        has_restrictive_rule = any(
            re.search(r"\b(drop|reject)\b", line, re.IGNORECASE)
            for line in lines
        )
        if has_input_hook and (has_restrictive_policy or has_restrictive_rule):
            detected_managers.append("nftables")
        elif "table " in nft:
            observations.append("nftables ruleset has no detected INPUT/FORWARD drop or reject policy")

    iptables_protected = False
    iptables_found = False
    for command in ("iptables", "ip6tables"):
        rules = inspect(command, ["-S"])
        if rules is None:
            continue
        iptables_found = True
        if re.search(r"(?im)^-P\s+(INPUT|FORWARD)\s+(DROP|REJECT)\s*$", rules):
            iptables_protected = True
        if re.search(
            r"(?im)^-A\s+(INPUT|FORWARD)\b.*\s-j\s+(DROP|REJECT)\b",
            rules,
        ):
            iptables_protected = True

    if iptables_protected:
        detected_managers.append("iptables/ip6tables")
    elif iptables_found:
        observations.append("iptables/ip6tables found, but INPUT/FORWARD have no detected DROP/REJECT policy or rules")

    if detected_managers:
        return Check(
            "Firewall protection",
            True,
            "active filtering detected: " + ", ".join(dict.fromkeys(detected_managers)),
            required=False,
        )

    detail = "No active firewall protection was detected."
    if observations:
        detail += " " + "; ".join(observations) + "."
    detail += " Install and configure a firewall manually (for example, UFW)."
    return Check("Firewall protection", False, detail, required=False)

def collect_platform_checks(
    *,
    os_release_path: Path = Path("/etc/os-release"),
    machine: str | None = None,
    python_version: tuple[int, int] | None = None,
    strict_os_release: bool = False,
) -> list[Check]:
    """Collect the platform requirements shared by diagnostics and apply mode."""
    try:
        os_info = parse_os_release(os_release_path.read_text(encoding="utf-8"))
    except OSError:
        if strict_os_release:
            raise
        os_info = {}

    distro_ok = supported_distribution(os_info)
    distro_name = os_info.get("PRETTY_NAME", "Unknown distribution")
    actual_machine = machine or platform.machine()
    arch = supported_architecture(actual_machine)
    version = python_version or (sys.version_info.major, sys.version_info.minor)

    return [
        Check(
            "Operating system", distro_ok,
            f"{distro_name}; supported: Ubuntu Server 24.04 LTS, Debian 12 (Bookworm), or Debian 13 (Trixie)",
        ),
        Check(
            "Architecture", arch is not None,
            f"{actual_machine} ({arch or 'unsupported'}); supported: amd64, arm64",
        ),
        Check(
            "Python", version >= (3, 11),
            f"{version[0]}.{version[1]}; required: 3.11 or newer",
        ),
    ]


def collect_checks(
    *,
    os_release_path: Path = Path("/etc/os-release"),
    root_path: Path = Path("/"),
    machine: str | None = None,
    python_version: tuple[int, int] | None = None,
    command_exists: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    systemd_path: Path = Path("/run/systemd/system"),
    proc_net: Path = Path("/proc/net"),
    domain: str | None = None,
    ip: str | None = None,
    resolver: Callable = socket.getaddrinfo,
) -> list[Check]:
    checks = collect_platform_checks(
        os_release_path=os_release_path,
        machine=machine,
        python_version=python_version,
    )

    for command in ("apt-get", "systemctl", "nginx", "openssl", "curl", "certbot"):
        path = command_exists(command)
        if command == "certbot" and path is None and Path("/snap/bin/certbot").is_file():
            path = "/snap/bin/certbot"
        required = command not in {"nginx", "certbot"}
        checks.append(Check(command, path is not None, path or "not found", required=required))
        if command == "certbot" and path:
            try:
                version_result = run([path, "--version"], check=False, capture_output=True, text=True, timeout=10)
                version_text = (version_result.stdout or version_result.stderr or "").strip()
                match = re.search(r"(\d+\.\d+(?:\.\d+)?)", version_text)
                detail = f"version {match.group(1)}" if version_result.returncode == 0 and match else "version could not be determined"
                checks.append(Check("Certbot version", version_result.returncode == 0 and bool(match),
                                    detail + ("; IP certificates require 5.4.0 or newer" if not match or tuple((list(int(x) for x in match.group(1).split(".")) + [0, 0])[:3]) < (5, 4, 0) else ""),
                                    required=False))
            except (OSError, subprocess.SubprocessError) as exc:
                checks.append(Check("Certbot version", False,
                                    f"could not inspect Certbot ({exc.__class__.__name__})", required=False))

    checks.append(detect_firewall(command_exists=command_exists, run=run))

    has_systemd = systemd_path.exists() and command_exists("systemctl") is not None
    checks.append(Check("systemd", has_systemd,
                        "systemd runtime detected" if has_systemd else "systemd runtime not detected"))

    nginx_path = command_exists("nginx")
    if nginx_path:
        try:
            result = run([nginx_path, "-t"], check=False, capture_output=True, text=True, timeout=15)
            nginx_ok = result.returncode == 0
            lines = (result.stderr or result.stdout or "").strip().splitlines()
            detail = lines[-1] if lines else ("configuration test passed" if nginx_ok else "nginx -t failed")
        except (OSError, subprocess.SubprocessError) as exc:
            nginx_ok = False
            detail = f"could not run nginx -t ({exc.__class__.__name__})"
        checks.append(Check("Nginx configuration", nginx_ok, detail, required=False))
        systemctl_path = command_exists("systemctl")
        if systemctl_path:
            try:
                active = run([systemctl_path, "is-active", "--quiet", "nginx"], check=False, timeout=10)
                checks.append(Check("Nginx service", active.returncode == 0,
                                    "active" if active.returncode == 0 else "not active", required=False))
            except (OSError, subprocess.SubprocessError) as exc:
                checks.append(Check("Nginx service", False,
                                    f"could not inspect service ({exc.__class__.__name__})", required=False))
        else:
            checks.append(Check("Nginx service", False, "systemctl not found", required=False))
        try:
            dump = run([nginx_path, "-T"], check=False, capture_output=True, text=True, timeout=20)
            if dump.returncode == 0:
                config = dump.stdout or ""
                server_blocks = len(re.findall(r"(?m)^\s*server\s*\{", config))
                listen_lines = len(re.findall(r"(?m)^\s*listen\s+", config))
                default_listeners = len(re.findall(r"(?m)^\s*listen\s+[^;]*\bdefault_server\b", config))
                detail = (f"configuration readable; {server_blocks} server block(s), "
                          f"{listen_lines} listen directive(s), {default_listeners} default listener(s)")
                checks.append(Check("Nginx topology", True, detail, required=False))
            else:
                checks.append(Check("Nginx topology", False,
                                    "nginx -T could not read the active configuration", required=False))
        except (OSError, subprocess.SubprocessError) as exc:
            checks.append(Check("Nginx topology", False,
                                f"could not inspect configuration ({exc.__class__.__name__})", required=False))
    else:
        checks.append(Check("Nginx configuration", False,
                            "Nginx is not installed; automatic web integration will be unavailable (loopback-only install can still be selected)",
                            required=False))

    ports = listening_tcp_ports(proc_net)
    if ports is None:
        checks.append(Check("TCP ports 80/443", False,
                            "could not inspect listening sockets", required=False))
    else:
        used = [str(port) for port in (80, 443) if port in ports]
        detail = f"listening: {', '.join(used)}" if used else "neither port is currently listening"
        checks.append(Check("TCP ports 80/443", True,
                            detail + "; this is a local socket check only. Public TCP 80 reachability is verified by the ACME HTTP-01 challenge; existing listeners are never stopped or replaced.",
                            required=False))

    try:
        free_bytes = shutil.disk_usage(root_path).free
        free_gib = free_bytes / (1024 ** 3)
        enough_space = free_bytes >= 1024 ** 3
        checks.append(Check("Free disk space", enough_space,
                            f"{free_gib:.1f} GiB free; recommended minimum: 1 GiB"))
    except OSError:
        checks.append(Check("Free disk space", False,
                            "could not inspect filesystem space", required=False))

    target_check = check_target(domain, ip, resolver)
    if target_check:
        checks.append(target_check)
    else:
        checks.append(Check("Access target", True,
                            "not supplied; domain/IP checks deferred until access mode is selected",
                            required=False))

    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only VPS installer preflight checks")
    parser.add_argument("--check", action="store_true", help="run checks without changing the system")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--domain", help="optional UI domain to validate and resolve")
    target.add_argument("--ip", help="optional public UI IP address to validate")
    args = parser.parse_args()
    if not args.check:
        parser.error("this milestone only supports the read-only --check mode")

    checks = collect_checks(domain=args.domain, ip=args.ip)
    print("Mihomo Subscription Generator — VPS preflight")
    print("Read-only: no files, packages, services, firewall rules, or Nginx settings will be changed.\n")
    for item in checks:
        status = "OK" if item.ok else ("WARN" if not item.required else "FAIL")
        if item.name == "Firewall protection" and not item.ok:
            red_bold = "\033[1;31m"
            reset = "\033[0m"
            print(f"{red_bold}!!! FIREWALL NOT DETECTED !!!{reset}")
            print(f"{red_bold}{item.detail}{reset}")
        else:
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
