"""Interactive certificate selection for the installer."""
from __future__ import annotations

import subprocess
from pathlib import Path

from .console import ask
from .certificates import (
    Certificate,
    find_matching_certificates,
    validate_certificate,
)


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
