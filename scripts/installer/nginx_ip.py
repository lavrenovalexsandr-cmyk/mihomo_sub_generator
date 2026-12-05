#!/usr/bin/env python3
"""IPv4 validation."""
from __future__ import annotations

import ipaddress


def validate_ipv4(value: str) -> str:
    parsed = ipaddress.ip_address(value)
    if not isinstance(parsed, ipaddress.IPv4Address) or not parsed.is_global:
        raise ValueError("IP TLS mode currently requires a public global IPv4 address")
    return str(parsed)
