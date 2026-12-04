from __future__ import annotations

import os
import pytest
from scripts.installer import nginx_domain
from scripts.installer.nginx_domain import render_deploy_hook, render_https_config, validate_domain


def test_validate_domain_normalizes_and_rejects_invalid_values():
    assert validate_domain("Panel.Example.COM.") == "panel.example.com"
    assert validate_domain("панель.example") == "xn--80aksgi6f.example"
    for value in ("", "-bad.example.com", "bad..example.com", "localhost", "example.com/path"):
        with pytest.raises(ValueError):
            validate_domain(value)



def test_domain_tls_vhost_does_not_embed_application_route():
    config = render_https_config(
        "panel.example.com", 38127, "/AbCdEf0123456789AbCdEf0123456789/"
    )
    assert "server_name panel.example.com;" in config
    assert "return 404;" in config
    assert "proxy_pass" not in config
    assert "location ^~ /AbCdEf0123456789AbCdEf0123456789/" not in config



def test_domain_deploy_hook_validates_and_reloads_nginx():
    hook = render_deploy_hook()
    assert hook.startswith("#!/bin/sh\nset -eu\n")
    assert "/usr/sbin/nginx -t" in hook
    assert "/usr/bin/systemctl reload nginx" in hook



def test_acme_directories_ignore_restrictive_umask(tmp_path):
    webroot = tmp_path / "acme"
    created = []
    previous = os.umask(0o077)
    try:
        challenge = nginx_domain._prepare_acme_webroot(webroot, created)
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
            assert request.get_header("Host") == "panel.example.com"
            assert timeout == 5
            probe = challenge / request.full_url.rsplit("/", 1)[-1]
            return FakeResponse(probe.read_bytes())

    monkeypatch.setattr(
        nginx_domain.urllib.request,
        "build_opener",
        lambda *args: FakeOpener(),
    )
    nginx_domain._verify_acme_webroot("panel.example.com", challenge)
    assert list(challenge.iterdir()) == []

def test_acme_preflight_failure_saves_diagnostic_reference(tmp_path, monkeypatch):
    challenge = tmp_path / "acme" / ".well-known" / "acme-challenge"
    challenge.mkdir(parents=True)
    diagnostic = tmp_path / "acme-preflight.log"

    class FailingOpener:
        def open(self, request, timeout):
            assert request.get_header("Host") == "panel.example.com"
            assert timeout == 5
            raise RuntimeError("simulated HTTP 404")

    monkeypatch.setattr(
        nginx_domain.urllib.request,
        "build_opener",
        lambda *args: FailingOpener(),
    )

    def save_diagnostic(host, challenge_dir, probe, error):
        assert host == "panel.example.com"
        assert challenge_dir == challenge
        assert probe.is_file()
        assert "404" in str(error)
        diagnostic.write_text("captured nginx state", encoding="utf-8")
        return diagnostic

    monkeypatch.setattr(nginx_domain, "_capture_acme_preflight_diagnostics", save_diagnostic)

    with pytest.raises(RuntimeError, match="Diagnostic snapshot"):
        nginx_domain._verify_acme_webroot("panel.example.com", challenge)

    assert diagnostic.read_text(encoding="utf-8") == "captured nginx state"
    assert list(challenge.iterdir()) == []
