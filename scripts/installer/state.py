"""Validated, non-secret installer state with atomic persistence."""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .file_ops import atomic_write_text
from typing import Literal


_DOMAIN_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_UI_PATH = re.compile(r"^/[A-Za-z0-9_-]{24,64}/$")
_ALLOWED_FIELDS = {
    "schema_version",
    "access_mode",
    "access_host",
    "internal_port",
    "ui_path",
    "created_at",
    "nginx_server_file",
    "nginx_include_file",
    "nginx_config_file",
    "nginx_enabled_file",
    "nginx_certificate_file",
    "nginx_key_file",
    "nginx_certificate_source",
    "certbot_certificate_name",
    "standard_subscription_path",
}


@dataclass(frozen=True)
class InstallState:
    schema_version: int
    access_mode: Literal["domain", "ip"]
    access_host: str
    internal_port: int
    ui_path: str
    created_at: str
    nginx_server_file: str | None = None
    nginx_include_file: str | None = None
    nginx_config_file: str | None = None
    nginx_enabled_file: str | None = None
    nginx_certificate_file: str | None = None
    nginx_key_file: str | None = None
    nginx_certificate_source: Literal["existing", "letsencrypt"] | None = None
    certbot_certificate_name: str | None = None
    standard_subscription_path: str | None = None

    def validate(self) -> None:
        if not isinstance(self.schema_version, int) or isinstance(self.schema_version, bool) or self.schema_version != 1:
            raise ValueError("Unsupported installer state schema")

        if not isinstance(self.access_mode, str) or self.access_mode not in {"domain", "ip"}:
            raise ValueError("Access mode must be 'domain' or 'ip'")

        if not isinstance(self.access_host, str):
            raise ValueError("Access host must be a string")
        host = self.access_host.strip()
        if not host or host != self.access_host:
            raise ValueError("Access host must be a non-empty normalized value")

        if self.access_mode == "ip":
            try:
                ipaddress.ip_address(host)
            except ValueError as exc:
                raise ValueError("IP access mode requires a valid IP address") from exc
        else:
            if len(host) > 253 or host.endswith("."):
                raise ValueError("Domain name is invalid")
            try:
                ascii_host = host.encode("idna").decode("ascii").lower()
            except UnicodeError as exc:
                raise ValueError("Domain name is invalid") from exc
            labels = ascii_host.split(".")
            if len(labels) < 2 or any(not _DOMAIN_LABEL.fullmatch(label) for label in labels):
                raise ValueError("Domain name must be a valid fully qualified hostname")

        if not isinstance(self.internal_port, int) or isinstance(self.internal_port, bool) or not 1024 <= self.internal_port <= 65535:
            raise ValueError("Internal application port must be between 1024 and 65535")

        if not isinstance(self.ui_path, str) or not _UI_PATH.fullmatch(self.ui_path):
            raise ValueError("UI path must be a high-entropy single path segment")

        try:
            if not isinstance(self.created_at, str):
                raise ValueError
            datetime.fromisoformat(self.created_at.replace("Z", "+00:00"))
        except (AttributeError, ValueError) as exc:
            raise ValueError("created_at must be an ISO-8601 timestamp") from exc

        for field_name in ("nginx_server_file", "nginx_include_file", "nginx_config_file", "nginx_enabled_file", "nginx_certificate_file", "nginx_key_file"):
            value = getattr(self, field_name)
            if value is not None and (not isinstance(value, str) or not Path(value).is_absolute()):
                raise ValueError(f"{field_name} must be an absolute path")

        if bool(self.nginx_server_file) != bool(self.nginx_include_file):
            raise ValueError("Incomplete legacy Nginx route ownership metadata")
        if bool(self.nginx_config_file) != bool(self.nginx_enabled_file):
            raise ValueError("Incomplete standalone Nginx ownership metadata")
        if self.nginx_config_file and self.nginx_server_file:
            raise ValueError("Legacy Nginx route and standalone vhost metadata cannot coexist")
        if bool(self.nginx_certificate_file) != bool(self.nginx_key_file):
            raise ValueError("Incomplete Nginx TLS certificate metadata")
        if self.nginx_config_file and not (self.nginx_certificate_file and self.nginx_key_file):
            raise ValueError("Managed Nginx vhost requires saved TLS certificate paths")
        if self.nginx_certificate_source not in {None, "existing", "letsencrypt"}:
            raise ValueError("nginx_certificate_source must be existing or letsencrypt")
        if self.nginx_certificate_source == "letsencrypt":
            if not isinstance(self.certbot_certificate_name, str) or not re.fullmatch(
                r"mihomo-sub-generator-[a-f0-9]{12}", self.certbot_certificate_name
            ):
                raise ValueError("Let's Encrypt state requires a valid Certbot certificate name")
        elif self.certbot_certificate_name is not None:
            raise ValueError("Certbot certificate name is valid only for Let's Encrypt certificates")

        if self.standard_subscription_path is not None:
            value = self.standard_subscription_path
            if (
                not isinstance(value, str)
                or not value.startswith("/")
                or "?" in value
                or "#" in value
                or ".." in value.split("/")
                or "\x00" in value
            ):
                raise ValueError("Standard subscription path is invalid")

    def to_dict(self) -> dict:
        self.validate()
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict) -> "InstallState":
        if not isinstance(value, dict):
            raise ValueError("Installer state must be a JSON object")
        unknown = set(value) - _ALLOWED_FIELDS
        if unknown:
            raise ValueError("Installer state contains unknown fields")
        required = {
            "schema_version",
            "access_mode",
            "access_host",
            "internal_port",
            "ui_path",
            "created_at",
        }
        missing = required - set(value)
        if missing:
            raise ValueError("Installer state is missing required fields")
        state = cls(**value)
        state.validate()
        return state


def save_state(path: Path, state: InstallState) -> None:
    """Atomically save non-secret state as a root-readable 0600 JSON file."""
    payload = json.dumps(state.to_dict(), ensure_ascii=False, indent=2) + "\n"
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    atomic_write_text(path, payload, 0o600, fsync_directory=True)


def load_state(path: Path) -> InstallState:
    with Path(path).open("r", encoding="utf-8") as stream:
        value = json.load(stream)
    return InstallState.from_dict(value)
