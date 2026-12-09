"""Shared certificate discovery, validation and interactive selection."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
import subprocess

from .commands import run_command

from .settings import OPENSSL, SYSTEM_LETSENCRYPT_LIVE_DIR

LE_LIVE_DIRS = (SYSTEM_LETSENCRYPT_LIVE_DIR,)


@dataclass(frozen=True)
class Certificate:
    """A validated certificate/key pair selected for one access target."""

    certificate: Path
    private_key: Path
    source: str


def _run(
    command: list[str],
    *,
    timeout: int = 20,
    runner: Callable[..., subprocess.CompletedProcess] = run_command,
) -> subprocess.CompletedProcess:
    try:
        return runner(command, timeout=timeout, capture_output=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Could not inspect certificate files: {exc}") from exc


def validate_certificate(
    mode: str,
    host: str,
    certificate: Path,
    private_key: Path,
    *,
    runner: Callable[..., subprocess.CompletedProcess] = run_command,
) -> None:
    """Require an unexpired certificate with a valid SAN and matching unencrypted key."""
    if mode not in {"ip", "domain"}:
        raise ValueError("Certificate target mode must be ip or domain")
    certificate = Path(certificate).expanduser()
    private_key = Path(private_key).expanduser()
    if not certificate.is_absolute() or not certificate.is_file():
        raise ValueError(f"Certificate file does not exist or is not an absolute path: {certificate}")
    if not private_key.is_absolute() or not private_key.is_file():
        raise ValueError(f"Private key file does not exist or is not an absolute path: {private_key}")

    _run([OPENSSL, "x509", "-in", str(certificate), "-noout", "-checkend", "86400"], runner=runner)
    san_result = _run(
        [OPENSSL, "x509", "-in", str(certificate), "-noout", "-ext", "subjectAltName"],
        runner=runner,
    )
    san_entries = re.findall(r"(?:DNS|IP Address):[^,\s]+", san_result.stdout or "")
    if mode == "domain":
        san_entries = [entry.lower() for entry in san_entries]
        host = host.lower()
    expected = f"IP Address:{host}" if mode == "ip" else f"dns:{host}"
    exact_match = expected in san_entries
    wildcard_match = False
    if mode == "domain" and not exact_match:
        wildcard_match = any(
            entry.startswith("dns:*.") and host.endswith("." + entry[6:])
            and host.count(".") == entry[6:].count(".") + 1
            for entry in san_entries
        )
    if not exact_match and not wildcard_match:
        raise ValueError(f"Certificate does not contain a subjectAltName valid for {host}")

    cert_public_key = _run(
        [OPENSSL, "x509", "-in", str(certificate), "-pubkey", "-noout"],
        runner=runner,
    ).stdout
    try:
        key_public_key = _run(
            [OPENSSL, "pkey", "-passin", "pass:", "-in", str(private_key), "-pubout"],
            runner=runner,
        ).stdout
    except ValueError as exc:
        raise ValueError("Private key must be valid, readable and not passphrase-protected") from exc
    if not cert_public_key or cert_public_key.strip() != (key_public_key or "").strip():
        raise ValueError("The private key does not match the selected certificate")



def resolve_certificate(
    mode: str,
    host: str,
    certificate: Path | str,
    private_key: Path | str,
    *,
    runner: Callable[..., subprocess.CompletedProcess] = run_command,
) -> Certificate:
    """Validate an explicitly supplied certificate/key pair without prompting."""
    certificate_path = Path(certificate).expanduser()
    private_key_path = Path(private_key).expanduser()
    validate_certificate(
        mode, host, certificate_path, private_key_path, runner=runner,
    )
    return Certificate(certificate_path, private_key_path, "preselected certificate")

def find_matching_certificates(
    mode: str,
    host: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess] = run_command,
) -> list[Certificate]:
    """Find valid matching Certbot lineages without modifying or claiming them."""
    found: list[Certificate] = []
    seen: set[tuple[str, str]] = set()
    for live_dir in LE_LIVE_DIRS:
        if not live_dir.is_dir():
            continue
        try:
            lineages = sorted(live_dir.iterdir(), key=lambda item: item.name.casefold())
        except OSError:
            continue
        for lineage in lineages:
            certificate = lineage / "fullchain.pem"
            private_key = lineage / "privkey.pem"
            identity = (str(certificate), str(private_key))
            if identity in seen or not certificate.is_file() or not private_key.is_file():
                continue
            try:
                validate_certificate(mode, host, certificate, private_key, runner=runner)
            except (ValueError, OSError, subprocess.SubprocessError):
                continue
            seen.add(identity)
            found.append(Certificate(certificate, private_key, f"Certbot: {lineage.name}"))
    return found
