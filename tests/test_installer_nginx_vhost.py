from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from scripts.installer import nginx_vhost as vhost


HOST = "generator.example.net"
CERT = "/etc/ssl/generator/fullchain.pem"
KEY = "/etc/ssl/generator/privkey.pem"
PATH = "/AbCdEf0123456789AbCdEf0123456789/"


def _setup(monkeypatch, tmp_path):
    nginx = tmp_path / "nginx"
    nginx.write_text("#!/bin/sh\n", encoding="utf-8")
    systemctl = tmp_path / "systemctl"
    systemctl.write_text("#!/bin/sh\n", encoding="utf-8")
    available = tmp_path / "sites-available"
    enabled = tmp_path / "sites-enabled"
    available.mkdir()
    enabled.mkdir()
    config = available / "mihomo-sub-generator.conf"
    link = enabled / "mihomo-sub-generator.conf"
    monkeypatch.setattr(vhost, "NGINX", str(nginx))
    monkeypatch.setattr(vhost, "SYSTEMCTL", str(systemctl))
    monkeypatch.setattr(vhost, "CONFIG_FILE", config)
    monkeypatch.setattr(vhost, "ENABLED_FILE", link)
    monkeypatch.setattr(vhost, "_validate_certificate", lambda *args: None)
    monkeypatch.setattr(vhost, "_check_server_name_conflict", lambda *args: None)
    monkeypatch.setattr(vhost.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))
    monkeypatch.setattr(vhost, "run_command", lambda *args, **kwargs: SimpleNamespace(stdout="", stderr=""))
    return config, link


def _state(config, link, port=38127, path=PATH):
    return {
        "access_mode": "domain",
        "access_host": HOST,
        "internal_port": port,
        "ui_path": path,
        "nginx_config_file": str(config),
        "nginx_enabled_file": str(link),
        "nginx_certificate_file": CERT,
        "nginx_key_file": KEY,
    }


def test_render_vhost_is_standalone_and_proxies_only_secret_path():
    rendered = vhost.render_vhost("domain", HOST, 38127, PATH, CERT, KEY)
    assert vhost.MARKER in rendered
    assert "server_name generator.example.net;" in rendered
    assert "listen 443 ssl;" in rendered
    assert f"ssl_certificate {CERT};" in rendered
    assert f"ssl_certificate_key {KEY};" in rendered
    assert "proxy_pass http://127.0.0.1:38127;" in rendered
    assert f"location ^~ {PATH}" in rendered
    assert "include " not in rendered



def test_render_lets_encrypt_vhost_keeps_http01_webroot_for_renewal():
    rendered = vhost.render_vhost(
        "domain", HOST, 38127, PATH, CERT, KEY, certificate_source="letsencrypt"
    )
    assert "listen 80;" in rendered
    assert "server_name generator.example.net;" in rendered
    assert "root /var/lib/letsencrypt;" in rendered
    assert "location ^~ /.well-known/acme-challenge/" in rendered
    assert "try_files $uri =404;" in rendered
    assert "listen 443 ssl;" in rendered


def test_render_existing_certificate_does_not_open_http_port_80():
    rendered = vhost.render_vhost("domain", HOST, 38127, PATH, CERT, KEY)
    assert "listen 80;" not in rendered


@pytest.mark.parametrize("port", [0, 80, 443, 65536, True])
def test_render_vhost_rejects_invalid_internal_port(port):
    with pytest.raises(ValueError, match="Invalid loopback application port"):
        vhost.render_vhost("domain", HOST, port, PATH, CERT, KEY)


def test_render_vhost_rejects_non_absolute_certificate_paths():
    with pytest.raises(ValueError, match="absolute safe paths"):
        vhost.render_vhost("domain", HOST, 38127, PATH, "fullchain.pem", KEY)


def test_apply_creates_only_dedicated_config_and_symlink(monkeypatch, tmp_path):
    config, link = _setup(monkeypatch, tmp_path)
    result = vhost.apply_nginx_vhost("domain", HOST, 38127, PATH, CERT, KEY)

    assert result == (str(config), str(link))
    assert config.is_file()
    assert link.is_symlink()
    assert link.resolve() == config
    assert "proxy_pass http://127.0.0.1:38127;" in config.read_text(encoding="utf-8")


def test_apply_refuses_to_overwrite_unowned_dedicated_path(monkeypatch, tmp_path):
    config, _ = _setup(monkeypatch, tmp_path)
    config.write_text("server { # administrator-owned\n}\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="not recorded as installer-owned"):
        vhost.apply_nginx_vhost("domain", HOST, 38127, PATH, CERT, KEY)

    assert "administrator-owned" in config.read_text(encoding="utf-8")


def test_apply_updates_verified_managed_config_for_new_port_and_path(monkeypatch, tmp_path):
    config, link = _setup(monkeypatch, tmp_path)
    vhost.apply_nginx_vhost("domain", HOST, 38127, PATH, CERT, KEY)
    previous = _state(config, link)
    new_path = "/ZyXwVuTsRqPoNmLkJiHgFeDcBa987654/"
    vhost.apply_nginx_vhost(
        "domain", HOST, 49231, new_path, CERT, KEY, previous=previous
    )

    updated = config.read_text(encoding="utf-8")
    assert "proxy_pass http://127.0.0.1:49231;" in updated
    assert f"location ^~ {new_path}" in updated
    assert f"location ^~ {PATH}" not in updated
    assert link.is_symlink()


def test_apply_recreates_missing_enabled_symlink_from_saved_state(monkeypatch, tmp_path):
    config, link = _setup(monkeypatch, tmp_path)
    vhost.apply_nginx_vhost("domain", HOST, 38127, PATH, CERT, KEY)
    previous = _state(config, link)
    link.unlink()

    vhost.apply_nginx_vhost(
        "domain", HOST, 49231, PATH, CERT, KEY, previous=previous
    )

    assert config.is_file()
    assert link.is_symlink()
    assert link.resolve() == config
    assert "proxy_pass http://127.0.0.1:49231;" in config.read_text(encoding="utf-8")


def test_apply_refuses_manual_edits_to_managed_config(monkeypatch, tmp_path):
    config, link = _setup(monkeypatch, tmp_path)
    vhost.apply_nginx_vhost("domain", HOST, 38127, PATH, CERT, KEY)
    previous = _state(config, link)
    config.write_text(config.read_text(encoding="utf-8") + "# manual edit\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="modified manually"):
        vhost.apply_nginx_vhost("domain", HOST, 49231, PATH, CERT, KEY, previous=previous)


def test_apply_recreates_missing_managed_file_from_saved_state(monkeypatch, tmp_path):
    config, link = _setup(monkeypatch, tmp_path)
    previous = _state(config, link)
    result = vhost.apply_nginx_vhost(
        "domain", HOST, 49231, PATH, CERT, KEY, previous=previous
    )

    assert result == (str(config), str(link))
    assert config.is_file()
    assert link.is_symlink()
    assert "proxy_pass http://127.0.0.1:49231;" in config.read_text(encoding="utf-8")


def test_conflict_check_rejects_another_https_vhost(monkeypatch, tmp_path):
    source = tmp_path / "other.conf"
    source.write_text(
        "server {\n    listen 443 ssl;\n    server_name generator.example.net;\n}\n",
        encoding="utf-8",
    )
    dump = (
        f"# configuration file {source}:\n"
        "server {\n    listen 443 ssl;\n    server_name generator.example.net;\n}\n"
    )
    monkeypatch.setattr(
        vhost, "run_command",
        lambda *args, **kwargs: SimpleNamespace(stdout=dump, stderr=""),
    )

    with pytest.raises(RuntimeError, match="already claims"):
        vhost._check_server_name_conflict(HOST)



def test_http_name_conflict_check_rejects_another_http_vhost(monkeypatch, tmp_path):
    source = tmp_path / "other-http.conf"
    source.write_text(
        "server {\\n    listen 80;\\n    server_name generator.example.net;\\n}\\n",
        encoding="utf-8",
    )
    dump = f"# configuration file {source}:\\n" + source.read_text(encoding="utf-8")
    monkeypatch.setattr(
        vhost, "run_command",
        lambda *args, **kwargs: SimpleNamespace(stdout=dump, stderr=""),
    )

    with pytest.raises(RuntimeError, match="already claims"):
        vhost._check_server_name_conflict(HOST, listen_port=80)


def test_failed_nginx_validation_restores_previous_vhost(monkeypatch, tmp_path):
    config, link = _setup(monkeypatch, tmp_path)
    vhost.apply_nginx_vhost("domain", HOST, 38127, PATH, CERT, KEY)
    previous = _state(config, link)
    old_content = config.read_text(encoding="utf-8")

    def fail_new_validation(command, **kwargs):
        if command == [vhost.NGINX, "-t"]:
            raise RuntimeError("simulated nginx syntax error")
        return SimpleNamespace(stdout="", stderr="")

    monkeypatch.setattr(vhost, "run_command", fail_new_validation)
    with pytest.raises(RuntimeError, match="previous managed configuration was restored"):
        vhost.apply_nginx_vhost(
            "domain", HOST, 49231, PATH, CERT, KEY, previous=previous
        )

    assert config.read_text(encoding="utf-8") == old_content
    assert link.is_symlink()
    assert link.resolve() == config


@pytest.mark.parametrize(
    "certificate",
    ["/etc/ssl/cert with spaces.pem", "/etc/ssl/$CERT.pem", "/etc/ssl/cert;reload.pem", "/etc/ssl/cert\\\\name.pem"],
)
def test_render_vhost_rejects_nginx_unsafe_certificate_paths(certificate):
    with pytest.raises(ValueError, match="Nginx metacharacters"):
        vhost.render_vhost("domain", HOST, 38127, PATH, certificate, KEY)


@pytest.mark.parametrize(
    "server_name",
    ["*.example.net", ".example.net", "~^generator\\.example\\.net$"],
)
def test_conflict_check_rejects_wildcard_and_regex_names(monkeypatch, tmp_path, server_name):
    source = tmp_path / "other.conf"
    source.write_text(
        f"server {{\n    listen 443 ssl;\n    server_name {server_name};\n}}\n",
        encoding="utf-8",
    )
    dump = f"# configuration file {source}:\n" + source.read_text(encoding="utf-8")
    monkeypatch.setattr(
        vhost, "run_command",
        lambda *args, **kwargs: SimpleNamespace(stdout=dump, stderr=""),
    )

    with pytest.raises(RuntimeError, match="already claims"):
        vhost._check_server_name_conflict(HOST)

def test_remove_deletes_only_verified_managed_config(monkeypatch, tmp_path):
    config, link = _setup(monkeypatch, tmp_path)
    vhost.apply_nginx_vhost("domain", HOST, 38127, PATH, CERT, KEY)
    vhost.remove_nginx_vhost(_state(config, link))

    assert not config.exists()
    assert not link.exists()
    assert not link.is_symlink()


def test_remove_refuses_manually_modified_config(monkeypatch, tmp_path):
    config, link = _setup(monkeypatch, tmp_path)
    vhost.apply_nginx_vhost("domain", HOST, 38127, PATH, CERT, KEY)
    config.write_text(config.read_text(encoding="utf-8") + "# manual edit\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="modified manually"):
        vhost.remove_nginx_vhost(_state(config, link))

    assert link.is_symlink()
