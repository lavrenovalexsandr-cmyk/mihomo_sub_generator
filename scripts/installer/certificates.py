"""Shared certificate discovery, validation and interactive selection."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
import subprocess

from .commands import run_command
from .console import ask

OPENSSL = "/usr/bin/openssl"
LE_LIVE_DIRS = (
    Path("/etc/letsencrypt/live"),
    Path("/etc/mihomo-sub-generator/letsencrypt/live"),
)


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
    expected = f"IP Address:{host}" if mode == "ip" else f"DNS:{host}"
    exact_match = expected in san_entries
    wildcard_match = False
    if mode == "domain" and not exact_match:
        wildcard_match = any(
            entry.startswith("DNS:*.") and host.endswith("." + entry[6:])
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


def choose_certificate(mode: str, host: str) -> Certificate | None:
    """Return a reused/custom pair, or None when Let's Encrypt issuance was selected."""
    matches = find_matching_certificates(mode, host)
    if matches:
        print("\nFound existing certificates matching this access target:")
        for index, item in enumerate(matches, start=1):
            print(f"  {index}) {item.source} — {item.certificate}")
        print("  L) Obtain a new Let's Encrypt certificate")
        print("  C) Use another certificate and private key")
        while True:
            answer = ask("Choose certificate [1..N/L/C] (Enter = 1): ").strip().casefold() or "1"
            if answer in {"l", "letsencrypt", "le"}:
                return None
            if answer in {"c", "custom"}:
                return _ask_custom_certificate(mode, host)
            if answer.isdigit() and 1 <= int(answer) <= len(matches):
                selected = matches[int(answer) - 1]
                print(f"Using existing certificate: {selected.source}")
                return selected
            print("Invalid choice.")
    print("\nNo existing valid certificate matching this target was found.")
    print("  1) Obtain a Let's Encrypt certificate")
    print("  2) Use my own certificate and private key")
    while True:
        answer = ask("Choose certificate source [1/2] (Enter = 1): ").strip().casefold() or "1"
        if answer in {"1", "le", "letsencrypt"}:
            return None
        if answer in {"2", "custom"}:
            return _ask_custom_certificate(mode, host)
        print("Invalid choice.")


def _ask_custom_certificate(mode: str, host: str) -> Certificate:
    while True:
        certificate = Path(ask("Full-chain certificate file path: ").strip()).expanduser()
        private_key = Path(ask("Private key file path (unencrypted): ").strip()).expanduser()
        try:
            validate_certificate(mode, host, certificate, private_key)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            print(f"Certificate validation failed: {exc}")
            answer = ask("Try different file paths? [Y/n] (Enter = yes): ").strip().casefold()
            if answer in {"n", "no"}:
                raise RuntimeError("Custom certificate selection was cancelled") from exc
            continue
        print("The certificate, subjectAltName, validity and private-key match checks passed.")
        return Certificate(certificate, private_key, "custom certificate")
