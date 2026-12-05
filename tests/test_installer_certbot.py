from __future__ import annotations

from scripts.installer import certbot


def test_parse_certbot_versions():
    assert certbot.parse_version("certbot 5.4.0") == (5, 4, 0)
    assert certbot.parse_version("certbot 5.8") == (5, 8, 0)
    assert certbot.parse_version("certbot version unknown") is None


def test_certificate_name_is_stable_and_does_not_expose_host():
    first = certbot.certificate_name("domain", "panel.example.net")
    second = certbot.certificate_name("domain", "panel.example.net")
    other = certbot.certificate_name("ip", "203.0.113.10")
    assert first == second
    assert first.startswith("mihomo-sub-generator-")
    assert len(first.rsplit("-", 1)[-1]) == 12
    assert "panel.example.net" not in first
    assert other != first


def test_acme_vhost_serves_only_challenge_path():
    rendered = certbot._render_acme_vhost("panel.example.net")
    assert "listen 80;" in rendered
    assert "server_name panel.example.net;" in rendered
    assert "root /var/lib/letsencrypt;" in rendered
    assert "try_files $uri =404;" in rendered
    assert "return 404;" in rendered
    assert "proxy_pass" not in rendered


def test_ip_certbot_version_requirement_is_explicit(monkeypatch):
    monkeypatch.setattr(certbot, "_install_certbot", lambda: "/usr/bin/certbot")
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    monkeypatch.setattr(
        certbot, "_run",
        lambda *args, **kwargs: type("Result", (), {"stdout": "certbot 5.3.0", "stderr": ""})(),
    )
    import pytest
    with pytest.raises(RuntimeError, match="5.4.0 or newer"):
        certbot.ensure_certbot("ip")
