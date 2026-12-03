from __future__ import annotations

import pytest

from scripts.installer.nginx_ip import (
    _check_fresh_nginx_topology,
    render_http_config,
    render_https_config,
    validate_ipv4,
)


def test_validate_ipv4_accepts_only_public_ipv4():
    assert validate_ipv4("89.125.129.24") == "89.125.129.24"
    for value in ("192.168.1.2", "2001:4860:4860::8888", "not-an-ip"):
        with pytest.raises(ValueError):
            validate_ipv4(value)


def test_http_config_serves_only_acme_challenges():
    config = render_http_config()
    assert "listen 80 default_server;" in config
    assert "location ^~ /.well-known/acme-challenge/" in config
    assert "root /var/lib/letsencrypt;" in config
    assert "return 404;" in config


def test_https_config_uses_ip_default_certificate_and_loopback_proxy():
    config = render_https_config("89.125.129.24", 38127, "/abcdefghijklmnopqrstuvwxyz123456/")
    assert "listen 443 ssl default_server;" in config
    assert "/etc/mihomo-sub-generator/letsencrypt/live/89.125.129.24/fullchain.pem" in config
    assert "/etc/mihomo-sub-generator/letsencrypt/live/89.125.129.24/privkey.pem" in config
    assert "proxy_pass http://127.0.0.1:38127/;" in config
    assert "location ^~ /abcdefghijklmnopqrstuvwxyz123456/" in config
    assert "access_log off;" in config


def test_https_config_rejects_bad_path_and_port():
    with pytest.raises(ValueError):
        render_https_config("89.125.129.24", 80, "/valid/")
    with pytest.raises(ValueError):
        render_https_config("89.125.129.24", 38127, "/bad")


def test_topology_check_allows_only_stock_default_site(tmp_path):
    conf_dir = tmp_path / "conf.d"
    sites = tmp_path / "sites-enabled"
    available = tmp_path / "sites-available"
    conf_dir.mkdir()
    sites.mkdir()
    available.mkdir()
    target = available / "default"
    target.write_text("stock default")
    link = sites / "default"
    link.symlink_to(target)
    managed = conf_dir / "mihomo-sub-generator-ip.conf"
    dump = f"include {conf_dir}/*.conf;\n# listen 443 ssl default_server;\nserver {{ listen 80 default_server; }}\n"
    _check_fresh_nginx_topology(
        dump,
        conf_dir=conf_dir,
        sites_enabled=sites,
        default_link=link,
        default_target=target,
        managed_conf=managed,
    )


def test_topology_check_refuses_custom_sites_and_tls(tmp_path):
    conf_dir = tmp_path / "conf.d"
    sites = tmp_path / "sites-enabled"
    conf_dir.mkdir()
    sites.mkdir()
    (conf_dir / "custom.conf").write_text("server {}")
    with pytest.raises(RuntimeError, match="Custom Nginx"):
        _check_fresh_nginx_topology(
            f"include {conf_dir}/*.conf;",
            conf_dir=conf_dir,
            sites_enabled=sites,
            default_link=sites / "default",
            default_target=tmp_path / "default",
            managed_conf=conf_dir / "managed.conf",
        )

    (conf_dir / "custom.conf").unlink()
    with pytest.raises(RuntimeError, match="HTTPS listener"):
        _check_fresh_nginx_topology(
            f"include {conf_dir}/*.conf;\nserver {{ listen 443 ssl; }}",
            conf_dir=conf_dir,
            sites_enabled=sites,
            default_link=sites / "default",
            default_target=tmp_path / "default",
            managed_conf=conf_dir / "managed.conf",
        )
