from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts.installer import certificates, certificate_selection


def _certificate_runner(*, san: str, key: str = "PUBLIC KEY"):
    def runner(command, **kwargs):
        if "-checkend" in command:
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        if "-ext" in command:
            return subprocess.CompletedProcess(command, 0, stdout=san, stderr="")
        if "-pubkey" in command:
            return subprocess.CompletedProcess(command, 0, stdout="PUBLIC KEY", stderr="")
        if command[1:2] == ["pkey"]:
            return subprocess.CompletedProcess(command, 0, stdout=key, stderr="")
        raise AssertionError(f"Unexpected command: {command}")
    return runner


def test_validate_certificate_accepts_exact_domain_and_matching_key(tmp_path):
    cert = tmp_path / "fullchain.pem"
    key = tmp_path / "privkey.pem"
    cert.write_text("certificate")
    key.write_text("private key")

    certificates.validate_certificate(
        "domain", "panel.example.com", cert, key,
        runner=_certificate_runner(san="DNS:panel.example.com, DNS:other.example.com"),
    )


def test_validate_certificate_accepts_single_label_wildcard_for_domain(tmp_path):
    cert = tmp_path / "fullchain.pem"
    key = tmp_path / "privkey.pem"
    cert.touch()
    key.touch()

    certificates.validate_certificate(
        "domain", "panel.example.com", cert, key,
        runner=_certificate_runner(san="DNS:*.example.com"),
    )
    with pytest.raises(ValueError, match="subjectAltName"):
        certificates.validate_certificate(
            "domain", "example.com", cert, key,
            runner=_certificate_runner(san="DNS:*.example.com"),
        )
    with pytest.raises(ValueError, match="subjectAltName"):
        certificates.validate_certificate(
            "domain", "deep.panel.example.com", cert, key,
            runner=_certificate_runner(san="DNS:*.example.com"),
        )


def test_validate_certificate_requires_exact_ip_san_and_matching_private_key(tmp_path):
    cert = tmp_path / "fullchain.pem"
    key = tmp_path / "privkey.pem"
    cert.touch()
    key.touch()

    with pytest.raises(ValueError, match="subjectAltName"):
        certificates.validate_certificate(
            "ip", "203.0.113.10", cert, key,
            runner=_certificate_runner(san="DNS:203.0.113.10"),
        )
    with pytest.raises(ValueError, match="does not match"):
        certificates.validate_certificate(
            "ip", "203.0.113.10", cert, key,
            runner=_certificate_runner(san="IP Address:203.0.113.10", key="OTHER KEY"),
        )


def test_find_matching_certificates_scans_lineages_without_modifying_them(tmp_path, monkeypatch):
    live = tmp_path / "live"
    matching = live / "panel"
    nonmatching = live / "other"
    matching.mkdir(parents=True)
    nonmatching.mkdir()
    for lineage in (matching, nonmatching):
        (lineage / "fullchain.pem").touch()
        (lineage / "privkey.pem").touch()
    monkeypatch.setattr(certificates, "LE_LIVE_DIRS", (live,))

    def runner(command, **kwargs):
        if "-checkend" in command:
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        if "-ext" in command:
            san = "DNS:panel.example.com" if "panel" in command[command.index("-in") + 1] else "DNS:other.example.com"
            return subprocess.CompletedProcess(command, 0, stdout=san, stderr="")
        if "-pubkey" in command or command[1:2] == ["pkey"]:
            return subprocess.CompletedProcess(command, 0, stdout="PUBLIC KEY", stderr="")
        raise AssertionError(command)

    found = certificates.find_matching_certificates("domain", "panel.example.com", runner=runner)
    assert len(found) == 1
    assert found[0].source == "Certbot: panel"
    assert (matching / "fullchain.pem").is_file()
    assert (matching / "privkey.pem").is_file()


def test_choose_certificate_offers_reuse_letsencrypt_and_custom(monkeypatch, tmp_path):
    existing = certificates.Certificate(tmp_path / "fullchain.pem", tmp_path / "privkey.pem", "Certbot: existing")
    monkeypatch.setattr(certificate_selection, "find_matching_certificates", lambda mode, host: [existing])
    answers = iter(["1"])
    monkeypatch.setattr(certificate_selection, "ask", lambda prompt: next(answers))
    assert certificate_selection.choose_certificate("domain", "panel.example.com") == existing

    answers = iter(["L"])
    monkeypatch.setattr(certificate_selection, "ask", lambda prompt: next(answers))
    assert certificate_selection.choose_certificate("domain", "panel.example.com") is None



def test_resolve_certificate_accepts_preselected_paths_without_prompting(tmp_path):
    cert = tmp_path / "fullchain.pem"
    key = tmp_path / "privkey.pem"
    cert.write_text("certificate")
    key.write_text("private key")

    selected = certificates.resolve_certificate(
        "domain", "panel.example.com", cert, key,
        runner=_certificate_runner(san="DNS:panel.example.com"),
    )

    assert selected.certificate == cert
    assert selected.private_key == key
    assert selected.source == "preselected certificate"


def test_resolve_certificate_rejects_missing_preselected_paths(tmp_path):
    cert = tmp_path / "fullchain.pem"
    key = tmp_path / "missing-privkey.pem"
    cert.touch()

    with pytest.raises(ValueError, match="Private key file does not exist"):
        certificates.resolve_certificate(
            "domain", "panel.example.com", cert, key,
            runner=_certificate_runner(san="DNS:panel.example.com"),
        )


def test_validate_certificate_accepts_exact_ip_san_and_matching_key(tmp_path):
    cert = tmp_path / "fullchain.pem"
    key = tmp_path / "privkey.pem"
    cert.touch()
    key.touch()

    certificates.validate_certificate(
        "ip", "203.0.113.10", cert, key,
        runner=_certificate_runner(san="IP Address:203.0.113.10"),
    )


def test_choose_certificate_without_matches_supports_custom_pair(monkeypatch, tmp_path):
    cert = tmp_path / "fullchain.pem"
    key = tmp_path / "privkey.pem"
    cert.touch()
    key.touch()
    monkeypatch.setattr(certificate_selection, "find_matching_certificates", lambda mode, host: [])
    monkeypatch.setattr(certificate_selection, "validate_certificate", lambda mode, host, certificate, private_key: None)
    answers = iter(["2", str(cert), str(key)])
    monkeypatch.setattr(certificate_selection, "ask", lambda prompt: next(answers))

    selected = certificate_selection.choose_certificate("ip", "203.0.113.10")

    assert selected == certificates.Certificate(cert, key, "custom certificate")


def test_choose_certificate_without_matches_defaults_to_letsencrypt(monkeypatch):
    monkeypatch.setattr(certificate_selection, "find_matching_certificates", lambda mode, host: [])
    monkeypatch.setattr(certificate_selection, "ask", lambda prompt: "")
    assert certificate_selection.choose_certificate("domain", "panel.example.com") is None

