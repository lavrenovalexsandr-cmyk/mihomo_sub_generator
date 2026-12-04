from __future__ import annotations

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
