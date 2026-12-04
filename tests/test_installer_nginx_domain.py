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



def test_certbot_failure_log_is_preserved_outside_rolled_back_tls_directories(
    monkeypatch, tmp_path
):
    logs = tmp_path / "temporary-logs"
    logs.mkdir()
    (logs / "letsencrypt.log").write_text(
        "authorization failed: connection refused", encoding="utf-8"
    )
    preserved_dir = tmp_path / "preserved"
    preserved_dir.mkdir()
    monkeypatch.setattr(nginx_domain, "LE_LOGS_DIR", logs)
    monkeypatch.setattr(nginx_domain, "FAILURE_LOG_DIR", preserved_dir)

    destination = nginx_domain._preserve_failure_log()

    assert destination is not None
    assert destination.parent == preserved_dir
    assert destination.read_text(encoding="utf-8") == "authorization failed: connection refused"
    assert destination.stat().st_mode & 0o777 == 0o600
