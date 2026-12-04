#!/usr/bin/env python3
"""IPv4 validation and compatibility wrapper for existing-Nginx integration."""
from __future__ import annotations

import ipaddress

from .nginx_shared import configure_nginx_route


def validate_ipv4(value: str) -> str:
    parsed = ipaddress.ip_address(value)
    if not isinstance(parsed, ipaddress.IPv4Address) or not parsed.is_global:
        raise ValueError("IP TLS mode currently requires a public global IPv4 address")
    return str(parsed)


def configure_ip_tls(ip: str, port: int, ui_path: str) -> tuple[str, str]:
    """Reuse the existing IP-compatible default HTTPS server and certificate."""
    return configure_nginx_route("ip", validate_ipv4(ip), port, ui_path)
