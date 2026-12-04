from __future__ import annotations

import pytest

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
