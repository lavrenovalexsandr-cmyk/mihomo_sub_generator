#!/usr/bin/env python3
"""Domain validation."""
from __future__ import annotations

import re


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
