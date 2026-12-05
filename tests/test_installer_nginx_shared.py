from __future__ import annotations

from pathlib import Path

import pytest

from scripts.installer.nginx_shared import (
    _candidate, _check_path_conflict, _config_sources, _route_config, _server_blocks,
)

DOMAIN = "panel.example.com"
UI_PATH = "/abcdefghijklmnopqrstuvwxyz123456/"


def _block(tmp_path: Path, config: str):
    source = tmp_path / "site.conf"
    source.write_text(config, encoding="utf-8")
    return _server_blocks(source, config)[0]


def test_parser_finds_https_server_nested_in_http_context(tmp_path):
    config = """
http {
    server {
        listen 443 ssl;
        server_name panel.example.com;
        ssl_certificate /etc/ssl/certs/site.pem;
        location / { try_files $uri $uri/ =404; }
    }
}
"""
    blocks = _server_blocks(tmp_path / "nginx.conf", config)
    assert len(blocks) == 1
    assert ("listen", "443", "ssl") in blocks[0].directives
    assert ("server_name", DOMAIN) in blocks[0].directives
    assert ("location", "/") in blocks[0].directives


def test_parser_ignores_comments_and_handles_quoted_braces(tmp_path):
    config = '''
server {
    listen 443 ssl;
    server_name panel.example.com;
    add_header X-Test "a { brace }";
    # server { listen 443 ssl; server_name fake.example.com; }
}
'''
    blocks = _server_blocks(tmp_path / "site.conf", config)
    assert len(blocks) == 1
    assert ("server_name", DOMAIN) in blocks[0].directives


def test_candidate_requires_exact_domain_and_https_listener(tmp_path):
    block = _block(tmp_path, """
server {
    listen 443 ssl;
    server_name panel.example.com www.panel.example.com;
    ssl_certificate /etc/ssl/certs/site.pem;
}
""")
    assert _candidate(block, "domain", DOMAIN)
    assert not _candidate(block, "domain", "other.example.com")


def test_ip_candidate_requires_https_default_server_and_server_name(tmp_path):
    valid = _block(tmp_path, """
server {
    listen 443 ssl default_server;
    server_name _;
    ssl_certificate /etc/ssl/certs/ip.pem;
}
""")
    not_default = _block(tmp_path, """
server {
    listen 443 ssl;
    server_name _;
    ssl_certificate /etc/ssl/certs/ip.pem;
}
""")
    assert _candidate(valid, "ip", "89.125.129.24")
    assert not _candidate(not_default, "ip", "89.125.129.24")


def test_root_location_does_not_conflict_but_overlapping_secret_path_does(tmp_path):
    safe = _block(tmp_path, """
server {
    listen 443 ssl;
    server_name panel.example.com;
    location / { try_files $uri $uri/ =404; }
}
""")
    _check_path_conflict(safe, UI_PATH)

    conflict = _block(tmp_path, f"""
server {{
    listen 443 ssl;
    server_name panel.example.com;
    location ^~ {UI_PATH} {{ proxy_pass http://127.0.0.1:8000; }}
}}
""")
    with pytest.raises(RuntimeError, match="conflicts"):
        _check_path_conflict(conflict, UI_PATH)


def test_route_config_only_defines_secret_path_and_loopback_proxy():
    config = _route_config(38127, UI_PATH)
    assert "# Added by mihomo-sub-generator; preserve this managed include." in config
    assert f"location = {UI_PATH.rstrip('/')}" in config
    assert f"location ^~ {UI_PATH}" in config
    assert "proxy_pass http://127.0.0.1:38127;" in config
    assert config.count("access_log off;") == 2
    assert "location / {" not in config
    assert "location = / {" not in config
    assert "return 404" not in config


def test_config_sources_resolves_file_markers(tmp_path):
    source = tmp_path / "site.conf"
    source.write_text("server {}\n", encoding="utf-8")
    dump = f"# configuration file {source}:\nserver {{}}\n"
    sources = _config_sources(dump)
    assert sources == [(source.resolve(), "server {}\n")]
