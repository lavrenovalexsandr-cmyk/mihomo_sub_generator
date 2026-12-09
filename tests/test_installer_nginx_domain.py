from __future__ import annotations

import pytest

from scripts.installer import nginx_domain
from scripts.installer.nginx_domain import (
    _check_domain_available,
    render_http_config,
    render_https_config,
    validate_domain,
)


def test_validate_domain_normalizes_and_rejects_invalid_values():
    assert validate_domain("Panel.Example.COM.") == "panel.example.com"
    assert validate_domain("панель.example") == "xn--80aksgi6f.example"
    for value in ("", "-bad.example.com", "bad..example.com", "localhost", "example.com/path"):
        with pytest.raises(ValueError):
            validate_domain(value)


def test_http_config_serves_acme_and_redirects_domain_only():
    config = render_http_config("panel.example.com")
    assert "listen 80;" in config
    assert "server_name panel.example.com;" in config
    assert "location ^~ /.well-known/acme-challenge/" in config
    assert "root /var/lib/mihomo-sub-generator-acme;" in config
    assert "return 301 https://panel.example.com$request_uri;" in config
    assert "default_server" not in config
    assert config.count("server_name panel.example.com;") == 1
    ipv6_config = render_http_config("panel.example.com", ipv6=True)
    assert "listen [::]:80;" in ipv6_config


def test_https_config_uses_domain_certificate_and_loopback_proxy():
    config = render_https_config(
        "panel.example.com", 38127, "/abcdefghijklmnopqrstuvwxyz123456/"
    )
    assert "listen 443 ssl;" in config
    assert "server_name panel.example.com;" in config
    assert "/etc/mihomo-sub-generator/letsencrypt/live/panel.example.com/fullchain.pem" in config
    assert "/etc/mihomo-sub-generator/letsencrypt/live/panel.example.com/privkey.pem" in config
    assert "proxy_pass http://127.0.0.1:38127;" in config
    assert "proxy_pass http://127.0.0.1:38127/;" not in config
    assert "location ^~ /abcdefghijklmnopqrstuvwxyz123456/" in config
    assert "access_log off;" in config
    assert config.count("server_name panel.example.com;") == 2
    ipv6_config = render_https_config(
        "panel.example.com", 38127, "/abcdefghijklmnopqrstuvwxyz123456/", ipv6=True
    )
    assert "listen [::]:80;" in ipv6_config
    assert "listen [::]:443 ssl;" in ipv6_config


def test_https_config_rejects_invalid_path_and_port():
    with pytest.raises(ValueError):
        render_https_config("panel.example.com", 80, "/valid/")
    with pytest.raises(ValueError):
        render_https_config("panel.example.com", 38127, "/bad")


def test_domain_topology_allows_unrelated_vhosts_and_rejects_conflicts(tmp_path, monkeypatch):
    managed = tmp_path / "mihomo-sub-generator-domain.conf"
    monkeypatch.setattr(nginx_domain, "MANAGED_CONF", managed)
    dump = (
        "include /etc/nginx/conf.d/*.conf;\n"
        "server { listen 80; server_name other.example.com; }\n"
        "server { listen 443 ssl; server_name other.example.com; }\n"
    )
    _check_domain_available(dump, "panel.example.com")

    with pytest.raises(RuntimeError, match="already has a virtual host"):
        _check_domain_available(dump + "server { server_name panel.example.com; }", "panel.example.com")

    with pytest.raises(RuntimeError, match="wildcard"):
        _check_domain_available(dump + "server { server_name *.example.com; }", "panel.example.com")

    with pytest.raises(RuntimeError, match="already has a virtual host"):
        _check_domain_available(dump + "server { server_name .example.com; }", "panel.example.com")


def test_domain_topology_requires_expected_include_and_managed_path(tmp_path, monkeypatch):
    managed = tmp_path / "mihomo-sub-generator-domain.conf"
    monkeypatch.setattr(nginx_domain, "MANAGED_CONF", managed)
    with pytest.raises(RuntimeError, match="does not include"):
        _check_domain_available("server {}", "panel.example.com")
    managed.write_text("keep")
    with pytest.raises(RuntimeError, match="Managed Nginx path"):
        _check_domain_available("include /etc/nginx/conf.d/*.conf;", "panel.example.com")
    assert managed.read_text() == "keep"



def test_local_curl_accepts_untrusted_staging_only(monkeypatch):
    monkeypatch.setattr(nginx_domain.settings, "USE_LETSENCRYPT_STAGING", True)
    assert nginx_domain._curl_tls_args() == ["--insecure"]
    monkeypatch.setattr(nginx_domain.settings, "USE_LETSENCRYPT_STAGING", False)
    assert nginx_domain._curl_tls_args() == []


def test_domain_certificate_uses_staging_lineage_and_can_switch_to_production(monkeypatch, tmp_path):
    commands = []
    monkeypatch.setattr(nginx_domain, "_run", lambda command, **kwargs: commands.append(command))
    certbot = tmp_path / "certbot"
    cert_args = [str(certbot), "certonly", "--domain", "panel.example.com"]

    monkeypatch.setattr(nginx_domain.settings, "USE_LETSENCRYPT_STAGING", True)
    nginx_domain._issue_domain_certificate(certbot, cert_args, "panel.example.com")
    assert commands[-1] == [
        *cert_args, "--cert-name", "panel.example.com", "--staging"
    ]

    monkeypatch.setattr(nginx_domain.settings, "USE_LETSENCRYPT_STAGING", False)
    nginx_domain._issue_domain_certificate(certbot, cert_args, "panel.example.com")
    assert commands[-1] == [
        *cert_args, "--cert-name", "panel.example.com"
    ]
    assert len(commands) == 2

def test_https_config_accepts_custom_certificate_and_can_disable_acme(tmp_path):
    certificate = tmp_path / "fullchain.pem"
    private_key = tmp_path / "privkey.pem"
    config = render_https_config(
        "panel.example.com", 38127, "/abcdefghijklmnopqrstuvwxyz123456/",
        certificate=certificate, private_key=private_key, acme_enabled=False,
    )
    assert f"ssl_certificate {certificate};" in config
    assert f"ssl_certificate_key {private_key};" in config
    assert "location ^~ /.well-known/acme-challenge/" not in config


def test_configure_domain_tls_accepts_preselected_certificate_paths(monkeypatch):
    selected = object()
    monkeypatch.setattr(
        nginx_domain, "resolve_certificate",
        lambda mode, host, cert, key: selected,
    )
    captured = {}
    monkeypatch.setattr(
        nginx_domain, "_configure_tls",
        lambda **kwargs: captured.update(kwargs) or nginx_domain.MANAGED_CONF,
    )

    result = nginx_domain.configure_domain_tls(
        "Panel.Example.COM", 38127, "/abcdefghijklmnopqrstuvwxyz123456/",
        certificate_path="/certs/fullchain.pem",
        private_key_path="/certs/privkey.pem",
    )

    assert result == nginx_domain.MANAGED_CONF
    assert captured["selected_certificate"] is selected
    assert captured["host"] == "panel.example.com"
    assert captured["mode"] == "domain"


def test_configure_domain_tls_requires_both_preselected_certificate_paths():
    with pytest.raises(ValueError, match="Both certificate_path and private_key_path"):
        nginx_domain.configure_domain_tls(
            "panel.example.com", 38127, "/abcdefghijklmnopqrstuvwxyz123456/",
            private_key_path="/certs/privkey.pem",
        )

