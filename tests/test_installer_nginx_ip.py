from __future__ import annotations

import subprocess

import pytest

from scripts.installer import nginx_ip
from scripts.installer.nginx_ip import (
    _check_fresh_nginx_topology,
    render_deploy_hook,
    render_http_config,
    render_https_config,
    validate_ipv4,
)


def test_validate_ipv4_accepts_only_public_ipv4():
    assert validate_ipv4("89.125.129.24") == "89.125.129.24"
    for value in ("192.168.1.2", "2001:4860:4860::8888", "not-an-ip"):
        with pytest.raises(ValueError):
            validate_ipv4(value)


def test_http_config_serves_only_acme_challenges_without_claiming_default_server():
    config = render_http_config("89.125.129.24")
    assert "listen 80;" in config
    assert "listen 80 default_server;" not in config
    assert "server_name 89.125.129.24;" in config
    assert "location ^~ /.well-known/acme-challenge/" in config
    assert "root /var/lib/mihomo-sub-generator-acme;" in config
    assert "return 404;" in config


def test_https_config_uses_ip_default_certificate_and_loopback_proxy():
    config = render_https_config("89.125.129.24", 38127, "/abcdefghijklmnopqrstuvwxyz123456/")
    assert "listen 443 ssl default_server;" in config
    assert "/etc/mihomo-sub-generator/letsencrypt/live/89.125.129.24/fullchain.pem" in config
    assert "/etc/mihomo-sub-generator/letsencrypt/live/89.125.129.24/privkey.pem" in config
    assert "proxy_pass http://127.0.0.1:38127;" in config
    assert "proxy_pass http://127.0.0.1:38127/;" not in config
    assert "location ^~ /abcdefghijklmnopqrstuvwxyz123456/" in config
    assert "access_log off;" in config


def test_https_config_rejects_bad_path_and_port():
    with pytest.raises(ValueError):
        render_https_config("89.125.129.24", 80, "/valid/")
    with pytest.raises(ValueError):
        render_https_config("89.125.129.24", 38127, "/bad")


def test_topology_check_allows_existing_http_only_sites_and_stock_default(tmp_path):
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
    dump = (
        f"include {conf_dir}/*.conf;\\n"
        "server { listen 80 default_server; server_name _; }\\n"
        "server { listen 8080; server_name internal.example; }\\n"
    )
    _check_fresh_nginx_topology(
        dump,
        conf_dir=conf_dir,
        sites_enabled=sites,
        default_link=link,
        default_target=target,
        managed_conf=managed,
        ip="89.125.129.24",
    )


def test_topology_check_refuses_existing_tls_or_duplicate_ip_vhost(tmp_path):
    conf_dir = tmp_path / "conf.d"
    sites = tmp_path / "sites-enabled"
    conf_dir.mkdir()
    sites.mkdir()
    common = {
        "conf_dir": conf_dir,
        "sites_enabled": sites,
        "default_link": sites / "default",
        "default_target": tmp_path / "default",
        "managed_conf": conf_dir / "managed.conf",
        "ip": "89.125.129.24",
    }
    with pytest.raises(RuntimeError, match="HTTPS listener"):
        _check_fresh_nginx_topology(
            f"include {conf_dir}/*.conf;\\nserver {{ listen 443 ssl; }}",
            **common,
        )

    with pytest.raises(RuntimeError, match="already has a virtual host"):
        _check_fresh_nginx_topology(
            f"include {conf_dir}/*.conf;\\nserver {{ listen 80; server_name 89.125.129.24; }}",
            **common,
        )


@pytest.mark.parametrize(
    "conflict_name",
    [
        "LE_CONFIG_DIR", "LE_WORK_DIR", "LE_LOGS_DIR", "WEBROOT",
        "DEPLOY_HOOK", "RENEW_SERVICE", "RENEW_TIMER",
    ],
)
def test_rollback_preserves_preexisting_certbot_paths(monkeypatch, tmp_path, conflict_name):
    paths = {
        "LE_CONFIG_DIR": tmp_path / "etc" / "app" / "letsencrypt",
        "LE_WORK_DIR": tmp_path / "var" / "app" / "letsencrypt-work",
        "LE_LOGS_DIR": tmp_path / "var" / "app" / "letsencrypt-logs",
        "WEBROOT": tmp_path / "var" / "app" / "letsencrypt-webroot",
        "DEPLOY_HOOK": tmp_path / "usr" / "local" / "sbin" / "cert-deploy",
        "RENEW_SERVICE": tmp_path / "systemd" / "renew.service",
        "RENEW_TIMER": tmp_path / "systemd" / "renew.timer",
    }
    for name, path in paths.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(nginx_ip, name, path)
    monkeypatch.setattr(nginx_ip, "LE_ARGS", [
        "--config-dir", str(paths["LE_CONFIG_DIR"]),
        "--work-dir", str(paths["LE_WORK_DIR"]),
        "--logs-dir", str(paths["LE_LOGS_DIR"]),
    ])

    nginx_binary = tmp_path / "nginx"
    nginx_binary.write_text("")
    systemctl = tmp_path / "systemctl"
    systemctl.write_text("")
    monkeypatch.setattr(nginx_ip, "NGINX", str(nginx_binary))
    monkeypatch.setattr(nginx_ip, "SYSTEMCTL", str(systemctl))
    # Keep this test independent of the host running pytest (which may have Nginx installed).
    monkeypatch.setattr(nginx_ip, "DEFAULT_LINK", tmp_path / "sites-enabled" / "default")
    monkeypatch.setattr(nginx_ip, "DEFAULT_TARGET", tmp_path / "sites-available" / "default")
    monkeypatch.setattr(nginx_ip, "_nginx_dump", lambda: "nginx config")
    monkeypatch.setattr(nginx_ip, "_check_fresh_nginx_topology", lambda dump: None)
    monkeypatch.setattr(
        nginx_ip.subprocess, "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 0),
    )

    conflict = paths[conflict_name]
    conflict.parent.mkdir(parents=True, exist_ok=True)
    if conflict_name in {"LE_CONFIG_DIR", "LE_WORK_DIR", "LE_LOGS_DIR", "WEBROOT"}:
        conflict.mkdir()
        sentinel = conflict / "keep-me"
        sentinel.write_text("pre-existing")
    else:
        conflict.write_text("pre-existing")
        sentinel = conflict

    with pytest.raises(RuntimeError, match="conflict|Refusing to overwrite"):
        nginx_ip.configure_ip_tls("89.125.129.24", 38127, "/abcdefghijklmnopqrstuvwxyz123456/")

    assert sentinel.read_text() == "pre-existing"

def test_deploy_hook_is_a_valid_multiline_shell_script():
    hook = render_deploy_hook()
    assert hook.startswith("#!/bin/sh\n")
    assert "set -eu\n" in hook
    assert hook.endswith("/usr/bin/systemctl reload nginx\n")

def test_topology_check_allows_additional_http_only_server_blocks(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    dump = (
        f"include {conf_dir}/*.conf;\\n"
        "server { listen 8080; server_name internal.example; }\\n"
    )
    _check_fresh_nginx_topology(
        dump,
        conf_dir=conf_dir,
        ip="89.125.129.24",
    )
from __future__ import annotations

import subprocess

import pytest

from scripts.installer import nginx_ip
from scripts.installer.nginx_ip import (
    _check_fresh_nginx_topology,
    render_deploy_hook,
    render_http_config,
    render_https_config,
    validate_ipv4,
)


def test_validate_ipv4_accepts_only_public_ipv4():
    assert validate_ipv4("89.125.129.24") == "89.125.129.24"
    for value in ("192.168.1.2", "2001:4860:4860::8888", "not-an-ip"):
        with pytest.raises(ValueError):
            validate_ipv4(value)


def test_http_config_serves_only_acme_challenges_without_claiming_default_server():
    config = render_http_config("89.125.129.24")
    assert "listen 80;" in config
    assert "listen 80 default_server;" not in config
    assert "server_name 89.125.129.24;" in config
    assert "location ^~ /.well-known/acme-challenge/" in config
    assert "root /var/lib/mihomo-sub-generator-acme;" in config
    assert "return 404;" in config


def test_https_config_uses_ip_default_certificate_and_loopback_proxy():
    config = render_https_config("89.125.129.24", 38127, "/abcdefghijklmnopqrstuvwxyz123456/")
    assert "listen 443 ssl default_server;" in config
    assert "/etc/mihomo-sub-generator/letsencrypt/live/89.125.129.24/fullchain.pem" in config
    assert "/etc/mihomo-sub-generator/letsencrypt/live/89.125.129.24/privkey.pem" in config
    assert "proxy_pass http://127.0.0.1:38127;" in config
    assert "proxy_pass http://127.0.0.1:38127/;" not in config
    assert "location ^~ /abcdefghijklmnopqrstuvwxyz123456/" in config
    assert "access_log off;" in config


def test_https_config_rejects_bad_path_and_port():
    with pytest.raises(ValueError):
        render_https_config("89.125.129.24", 80, "/valid/")
    with pytest.raises(ValueError):
        render_https_config("89.125.129.24", 38127, "/bad")


def test_topology_check_allows_existing_http_only_sites_and_stock_default(tmp_path):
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
    dump = (
        f"include {conf_dir}/*.conf;\\n"
        "server { listen 80 default_server; server_name _; }\\n"
        "server { listen 8080; server_name internal.example; }\\n"
    )
    _check_fresh_nginx_topology(
        dump,
        conf_dir=conf_dir,
        sites_enabled=sites,
        default_link=link,
        default_target=target,
        managed_conf=managed,
        ip="89.125.129.24",
    )


def test_topology_check_refuses_existing_tls_or_duplicate_ip_vhost(tmp_path):
    conf_dir = tmp_path / "conf.d"
    sites = tmp_path / "sites-enabled"
    conf_dir.mkdir()
    sites.mkdir()
    common = {
        "conf_dir": conf_dir,
        "sites_enabled": sites,
        "default_link": sites / "default",
        "default_target": tmp_path / "default",
        "managed_conf": conf_dir / "managed.conf",
        "ip": "89.125.129.24",
    }
    with pytest.raises(RuntimeError, match="HTTPS listener"):
        _check_fresh_nginx_topology(
            f"include {conf_dir}/*.conf;\\nserver {{ listen 443 ssl; }}",
            **common,
        )

    with pytest.raises(RuntimeError, match="already has a virtual host"):
        _check_fresh_nginx_topology(
            f"include {conf_dir}/*.conf;\\nserver {{ listen 80; server_name 89.125.129.24; }}",
            **common,
        )


@pytest.mark.parametrize(
    "conflict_name",
    [
        "LE_CONFIG_DIR", "LE_WORK_DIR", "LE_LOGS_DIR", "WEBROOT",
        "DEPLOY_HOOK", "RENEW_SERVICE", "RENEW_TIMER",
    ],
)
def test_rollback_preserves_preexisting_certbot_paths(monkeypatch, tmp_path, conflict_name):
    paths = {
        "LE_CONFIG_DIR": tmp_path / "etc" / "app" / "letsencrypt",
        "LE_WORK_DIR": tmp_path / "var" / "app" / "letsencrypt-work",
        "LE_LOGS_DIR": tmp_path / "var" / "app" / "letsencrypt-logs",
        "WEBROOT": tmp_path / "var" / "app" / "letsencrypt-webroot",
        "DEPLOY_HOOK": tmp_path / "usr" / "local" / "sbin" / "cert-deploy",
        "RENEW_SERVICE": tmp_path / "systemd" / "renew.service",
        "RENEW_TIMER": tmp_path / "systemd" / "renew.timer",
    }
    for name, path in paths.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(nginx_ip, name, path)
    monkeypatch.setattr(nginx_ip, "LE_ARGS", [
        "--config-dir", str(paths["LE_CONFIG_DIR"]),
        "--work-dir", str(paths["LE_WORK_DIR"]),
        "--logs-dir", str(paths["LE_LOGS_DIR"]),
    ])

    nginx_binary = tmp_path / "nginx"
    nginx_binary.write_text("")
    systemctl = tmp_path / "systemctl"
    systemctl.write_text("")
    monkeypatch.setattr(nginx_ip, "NGINX", str(nginx_binary))
    monkeypatch.setattr(nginx_ip, "SYSTEMCTL", str(systemctl))
    # Keep this test independent of the host running pytest (which may have Nginx installed).
    monkeypatch.setattr(nginx_ip, "DEFAULT_LINK", tmp_path / "sites-enabled" / "default")
    monkeypatch.setattr(nginx_ip, "DEFAULT_TARGET", tmp_path / "sites-available" / "default")
    monkeypatch.setattr(nginx_ip, "_nginx_dump", lambda: "nginx config")
    monkeypatch.setattr(nginx_ip, "_check_fresh_nginx_topology", lambda dump: None)
    monkeypatch.setattr(
        nginx_ip.subprocess, "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 0),
    )

    conflict = paths[conflict_name]
    conflict.parent.mkdir(parents=True, exist_ok=True)
    if conflict_name in {"LE_CONFIG_DIR", "LE_WORK_DIR", "LE_LOGS_DIR", "WEBROOT"}:
        conflict.mkdir()
        sentinel = conflict / "keep-me"
        sentinel.write_text("pre-existing")
    else:
        conflict.write_text("pre-existing")
        sentinel = conflict

    with pytest.raises(RuntimeError, match="conflict|Refusing to overwrite"):
        nginx_ip.configure_ip_tls("89.125.129.24", 38127, "/abcdefghijklmnopqrstuvwxyz123456/")

    assert sentinel.read_text() == "pre-existing"

def test_deploy_hook_is_a_valid_multiline_shell_script():
    hook = render_deploy_hook()
    assert hook.startswith("#!/bin/sh\n")
    assert "set -eu\n" in hook
    assert hook.endswith("/usr/bin/systemctl reload nginx\n")

def test_topology_check_refuses_additional_http_only_server_blocks(tmp_path):
    conf_dir = tmp_path / "conf.d"
    sites = tmp_path / "sites-enabled"
    conf_dir.mkdir()
    sites.mkdir()
    dump = (
        f"include {conf_dir}/*.conf;\n"
        "server { listen 8080; server_name internal.example; }\n"
    )
    with pytest.raises(RuntimeError, match="Unexpected Nginx server blocks"):
        _check_fresh_nginx_topology(
            dump,
            conf_dir=conf_dir,
            sites_enabled=sites,
            default_link=sites / "default",
            default_target=tmp_path / "default",
            managed_conf=conf_dir / "managed.conf",
        )
