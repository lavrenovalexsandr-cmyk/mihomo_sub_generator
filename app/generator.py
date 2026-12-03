"""Literal marker replacement. This module deliberately does not parse YAML."""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit

MARKERS = (
    "__CLIENT_SUBSCRIPTION_URL__",
    "__SUBSCRIPTION_UPDATE_INTERVAL__",
    "__DERIVED_PROVIDER_NAME__",
)
_UNKNOWN_MARKER = re.compile(r"__[A-Z][A-Z0-9_]*__")


class GenerationError(ValueError):
    """Raised when a template cannot be safely rendered."""


def provider_name(subscription_url: str) -> str:
    parsed = urlsplit(subscription_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise GenerationError("Subscription URL must be an absolute HTTP(S) URL")

    hostname = parsed.hostname.lower().replace(".", "-")
    # Keep the generated YAML key/path conservative and predictable.
    hostname = re.sub(r"[^a-z0-9-]", "-", hostname).strip("-")
    digest = hashlib.sha256(subscription_url.encode("utf-8")).hexdigest()[:8]
    if not hostname:
        raise GenerationError("Subscription URL hostname is invalid")
    return f"{hostname}-{digest}"


def render_template(template: str, subscription_url: str, interval: int) -> str:
    if not isinstance(interval, int) or isinstance(interval, bool) or not 60 <= interval <= 604800:
        raise GenerationError("Update interval must be between 60 and 604800 seconds")
    if not subscription_url or any(ch in subscription_url for ch in '\r\n"'):
        raise GenerationError("Subscription URL is empty or contains invalid characters")

    for marker in MARKERS:
        count = template.count(marker)
        if count == 0:
            raise GenerationError(f"Required marker is missing: {marker}")
        if marker != "__DERIVED_PROVIDER_NAME__" and count != 1:
            raise GenerationError(f"Marker must occur exactly once: {marker}")
        if marker == "__DERIVED_PROVIDER_NAME__" and count != 2:
            raise GenerationError(f"Marker must occur exactly twice: {marker}")

    values = {
        "__CLIENT_SUBSCRIPTION_URL__": subscription_url,
        "__SUBSCRIPTION_UPDATE_INTERVAL__": str(interval),
        "__DERIVED_PROVIDER_NAME__": provider_name(subscription_url),
    }
    result = template
    for marker, value in values.items():
        result = result.replace(marker, value)

    remaining = _UNKNOWN_MARKER.search(result)
    if remaining:
        raise GenerationError(f"Unresolved or unknown marker: {remaining.group(0)}")
    return result
