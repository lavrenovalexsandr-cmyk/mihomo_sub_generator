from __future__ import annotations

import os
import pytest
from scripts.installer import nginx_ip

from scripts.installer.nginx_ip import render_https_config, validate_ipv4


def test_validate_ipv4_accepts_only_public_ipv4():
    assert validate_ipv4("89.125.129.24") == "89.125.129.24"
    for value in ("192.168.1.2", "2001:4860:4860::8888", "not-an-ip"):
        with pytest.raises(ValueError):
            validate_ipv4(value)



def test_ip_tls_vhost_does_not_embed_application_route():
    config = render_https_config(
        "89.125.129.24", 38127, "/AbCdEf0123456789AbCdEf0123456789/"
    )
    assert "listen 443 ssl default_server;" in config
    assert "return 404;" in config
    assert "proxy_pass" not in config
    assert "location ^~ /AbCdEf0123456789AbCdEf0123456789/" not in config



def test_acme_directories_ignore_restrictive_umask(tmp_path):
    webroot = tmp_path / "acme"
    created = []
    previous = os.umask(0o077)
    try:
        challenge = nginx_ip._prepare_acme_webroot(webroot, created)
    finally:
        os.umask(previous)

    assert challenge.is_dir()
    assert created == [webroot, webroot / ".well-known", challenge]
    assert [directory.stat().st_mode & 0o777 for directory in created] == [
        0o755, 0o755, 0o755,
    ]


def test_acme_preflight_checks_nginx_response_and_removes_probe(tmp_path, monkeypatch):
    challenge = tmp_path / "acme" / ".well-known" / "acme-challenge"
    challenge.mkdir(parents=True)

    class FakeResponse:
        status = 200

        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return self.body

    class FakeOpener:
        def open(self, request, timeout):
            assert request.get_header("Host") == "89.125.129.24"
            assert timeout == 5
            probe = challenge / request.full_url.rsplit("/", 1)[-1]
            return FakeResponse(probe.read_bytes())

    monkeypatch.setattr(
        nginx_ip.urllib.request,
        "build_opener",
        lambda *args: FakeOpener(),
    )
    nginx_ip._verify_acme_webroot("89.125.129.24", challenge)
    assert list(challenge.iterdir()) == []

def test_acme_preflight_failure_saves_diagnostic_reference(tmp_path, monkeypatch):
    challenge = tmp_path / "acme" / ".well-known" / "acme-challenge"
    challenge.mkdir(parents=True)
    diagnostic = tmp_path / "acme-preflight.log"

    class FailingOpener:
        def open(self, request, timeout):
            assert request.get_header("Host") == "89.125.129.24"
            assert timeout == 5
            raise RuntimeError("simulated HTTP 404")

    monkeypatch.setattr(
        nginx_ip.urllib.request,
        "build_opener",
        lambda *args: FailingOpener(),
    )

    def save_diagnostic(host, challenge_dir, probe, error):
        assert host == "89.125.129.24"
        assert challenge_dir == challenge
        assert probe.is_file()
        assert "404" in str(error)
        diagnostic.write_text("captured nginx state", encoding="utf-8")
        return diagnostic

    monkeypatch.setattr(nginx_ip, "_capture_acme_preflight_diagnostics", save_diagnostic)

    with pytest.raises(RuntimeError, match="Diagnostic snapshot"):
        nginx_ip._verify_acme_webroot("89.125.129.24", challenge)

    assert diagnostic.read_text(encoding="utf-8") == "captured nginx state"
    assert list(challenge.iterdir()) == []
