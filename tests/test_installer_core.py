from __future__ import annotations

import re

import pytest

from scripts.installer import core
from scripts.installer.core import (
    choose_loopback_port,
    install,
    generate_ui_path,
    render_environment,
    render_service,
    systemd_environment_value,
    validate_admin_password,
    validate_admin_username,
)



def test_access_mode_menu_shows_domain_unavailable_and_accepts_ip(monkeypatch, capsys):
    answers = iter(["2", "1", "89.125.129.24"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    mode, host = core._ask_access_target()
    output = capsys.readouterr().out
    assert "1) IP address — available" in output
    assert "2) Domain name — not implemented yet" in output
    assert "Domain access mode is not implemented yet" in output
    assert mode == "ip"
    assert host == "89.125.129.24"


def test_access_mode_prompt_accepts_ip_literal(monkeypatch):
    answers = iter(["IP", "89.125.129.24"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    mode, host = core._ask_access_target()
    assert mode == "ip"
    assert host == "89.125.129.24"


def test_access_mode_prompt_accepts_ip_only(monkeypatch):
    answers = iter(["IP only", "89.125.129.24"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    mode, host = core._ask_access_target()
    assert mode == "ip"
    assert host == "89.125.129.24"

def test_admin_username_validation():
    assert validate_admin_username("admin.user-1") == "admin.user-1"
    for value in ("ab", "bad name", "admin;id", "user/name"):
        with pytest.raises(ValueError):
            validate_admin_username(value)


def test_admin_password_validation():
    password = "correct horse battery"
    assert validate_admin_password(password) == password
    for value in ("short", "line\nbreak", "nul\x00value"):
        with pytest.raises(ValueError):
            validate_admin_password(value)


def test_environment_values_are_quoted_and_newlines_rejected():
    assert systemd_environment_value('quote" and slash\\') == '"quote\\" and slash\\\\' + '"'
    rendered = render_environment({"APP_ADMIN_PASSWORD": 'p@ss"word\\tail'})
    assert rendered.startswith('APP_ADMIN_PASSWORD="')
    assert "\\\"" in rendered
    assert rendered.endswith('"\n')
    with pytest.raises(ValueError):
        systemd_environment_value("line\nvalue")


def test_generated_ui_path_has_high_entropy_shape():
    path = generate_ui_path()
    assert re.fullmatch(r"/[A-Za-z0-9_-]{32}/", path)


def test_port_selection_returns_unused_loopback_port():
    port = choose_loopback_port()
    assert 1024 <= port <= 65535


def test_systemd_unit_binds_only_to_ipv4_loopback_and_hardens_service():
    unit = render_service(38127)
    assert "--host 127.0.0.1 --port 38127" in unit
    assert "User=mihomo-sub-generator" in unit
    assert "NoNewPrivileges=true" in unit
    assert "ProtectSystem=strict" in unit
    assert "ReadWritePaths=/var/lib/mihomo-sub-generator" in unit

def test_install_refuses_unimplemented_domain_mode_before_preflight(monkeypatch, tmp_path):
    monkeypatch.setattr(
        core, "_preflight_for_apply",
        lambda: pytest.fail("preflight must not run for unsupported domain mode"),
    )
    with pytest.raises(RuntimeError, match="Domain access mode is not implemented"):
        install(tmp_path, "admin.user", "a sufficiently long password", "domain", "example.com")


def test_failed_install_stops_and_disables_newly_installed_nginx(monkeypatch, tmp_path):
    nginx = tmp_path / "nginx"
    nginx.write_text("binary placeholder")
    monkeypatch.setattr(core, "Path", lambda value: nginx if str(value) == "/usr/sbin/nginx" else __import__("pathlib").Path(value))
    calls = []
    monkeypatch.setattr(core.subprocess, "run", lambda command, **kwargs: calls.append(command))

    core._restore_nginx_if_newly_installed(False)

    assert calls == [
        [core.SYSTEMCTL, "stop", "nginx"],
        [core.SYSTEMCTL, "disable", "nginx"],
    ]


def test_failed_install_preserves_preexisting_nginx(monkeypatch):
    monkeypatch.setattr(core.subprocess, "run", lambda *args, **kwargs: pytest.fail("must not change Nginx"))
    core._restore_nginx_if_newly_installed(True)
