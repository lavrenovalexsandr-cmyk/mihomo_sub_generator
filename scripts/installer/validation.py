"""Shared syntax validation and normalization for installer access targets."""
from __future__ import annotations

import ipaddress
import re


_DOMAIN_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_domain(value: str) -> str:
    """Return a lowercase ASCII FQDN using the installer-supported IDNA form."""
    if not isinstance(value, str):
        raise ValueError("Domain must be a string")
    value = value.strip().rstrip(".").lower()
    try:
        value = value.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("Invalid internationalized domain name") from exc
    labels = value.split(".")
    if len(value) > 253 or len(labels) < 2 or any(
        not _DOMAIN_LABEL.fullmatch(label) for label in labels
    ) or not re.fullmatch(r"[a-z]{2,63}", labels[-1]):
        raise ValueError("A fully qualified DNS domain name is required")
    return value


def validate_public_ipv4(value: str) -> str:
    """Return a canonical public global IPv4 address; reject IPv6 and non-global IPs."""
    if not isinstance(value, str):
        raise ValueError("Invalid IP address")
    try:
        parsed = ipaddress.ip_address(value)
    except ValueError as exc:
        raise ValueError("Invalid IP address") from exc
    if not isinstance(parsed, ipaddress.IPv4Address) or not parsed.is_global:
        raise ValueError("IP TLS mode currently requires a public global IPv4 address")
    return str(parsed)
