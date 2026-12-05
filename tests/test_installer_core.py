from __future__ import annotations

import ast
import os
import re
import stat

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



def test_access_mode_menu_accepts_domain(monkeypatch, capsys):
    answers = iter(["2", "panel.example.com"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(core, "check_target", lambda domain, ip: type("Check", (), {"ok": True})())
    monkeypatch.setattr(core, "detect_public_ipv4", lambda: "89.125.129.24")
    monkeypatch.setattr(
        core, "check_domain_matches_ip",
        lambda domain, ip: type("Check", (), {"ok": True, "detail": "panel.example.com resolves to 89.125.129.24"})(),
    )
    mode, host = core._ask_access_target()
    output = capsys.readouterr().out
    assert "1) IP address" in output
    assert "2) Domain name" in output
    assert "Domain check passed" in output
    assert mode == "domain"
    assert host == "panel.example.com"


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

def test_reinstall_access_target_can_keep_current_target(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    mode, host = core._ask_access_target(
        current_mode="domain", current_host="panel.example.com"
    )
    assert (mode, host) == ("domain", "panel.example.com")
    assert "Keep current target (domain: panel.example.com)" in capsys.readouterr().out


def test_reinstall_access_target_can_switch_from_ip_to_domain(monkeypatch, capsys):
    answers = iter(["3", "panel.example.com"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(
        core, "check_target",
        lambda domain, ip: type("Check", (), {"ok": True, "detail": "DNS resolved"})(),
    )
    monkeypatch.setattr(core, "detect_public_ipv4", lambda: "89.125.129.24")
    monkeypatch.setattr(
        core, "check_domain_matches_ip",
        lambda domain, ip: type("Check", (), {
            "ok": True, "detail": "panel.example.com resolves to 89.125.129.24"
        })(),
    )
    mode, host = core._ask_access_target(
        current_mode="ip", current_host="89.125.129.24"
    )
    assert (mode, host) == ("domain", "panel.example.com")
    assert "Domain check passed" in capsys.readouterr().out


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
    unit = render_service(38127, "/AbCdEf0123456789AbCdEf0123456789")
    assert "--host 127.0.0.1 --port 38127" in unit
    assert "--root-path /AbCdEf0123456789AbCdEf0123456789" in unit
    assert "User=mihomo-sub-generator" in unit
    assert "NoNewPrivileges=true" in unit
    assert "ProtectSystem=strict" in unit
    assert "ReadWritePaths=/var/lib/mihomo-sub-generator" in unit



def test_service_entrypoint_rejects_directories_not_traversable_by_service_user(monkeypatch, tmp_path):
    install_dir = tmp_path / "app"
    venv_dir = install_dir / ".venv"
    bin_dir = venv_dir / "bin"
    bin_dir.mkdir(parents=True)
    entrypoint = bin_dir / "uvicorn"
    entrypoint.write_text("#!/usr/bin/python3\n", encoding="utf-8")
    entrypoint.chmod(0o755)
    for path in (install_dir, venv_dir, bin_dir):
        path.chmod(0o755)
    monkeypatch.setattr(core, "INSTALL_DIR", install_dir)

    assert core._validate_service_entrypoint() == entrypoint

    venv_dir.chmod(0o700)
    with pytest.raises(RuntimeError, match="cannot traverse"):
        core._validate_service_entrypoint()


def test_venv_creation_temporarily_uses_safe_permissions_and_restores_umask(monkeypatch, tmp_path):
    install_dir = tmp_path / "app"
    install_dir.mkdir()
    (install_dir / "requirements.txt").write_text("example==1.0\n", encoding="utf-8")
    monkeypatch.setattr(core, "INSTALL_DIR", install_dir)

    class FakeEnvBuilder:
        def __init__(self, **kwargs):
            assert kwargs == {"with_pip": True, "clear": False, "symlinks": True}

        def create(self, path):
            (path / "bin").mkdir(parents=True)
            pip = path / "bin" / "pip"
            pip.write_text("#!/bin/sh\n", encoding="utf-8")
            pip.chmod(0o755)
            uvicorn = path / "bin" / "uvicorn"
            uvicorn.write_text("#!/bin/sh\n", encoding="utf-8")
            uvicorn.chmod(0o755)

    monkeypatch.setattr(core.venv, "EnvBuilder", FakeEnvBuilder)
    monkeypatch.setattr(core, "_run", lambda *args, **kwargs: None)

    old_umask = os.umask(0o077)
    try:
        core._create_venv_and_install_requirements()
        current_umask = os.umask(0)
        os.umask(current_umask)
        assert current_umask == 0o077
    finally:
        os.umask(old_umask)

    assert stat.S_IMODE((install_dir / ".venv").stat().st_mode) == 0o755
    assert stat.S_IMODE((install_dir / ".venv" / "bin").stat().st_mode) == 0o755
    assert core._validate_service_entrypoint().is_file()

def test_web_setup_menu_defaults_to_skip(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    assert core._ask_web_setup() == "skip"


def test_web_setup_menu_accepts_automatic_and_cancel(monkeypatch):
    answers = iter(["1", "3"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    assert core._ask_web_setup() == "automatic"
    assert core._ask_web_setup() == "cancel"


def test_ensure_nginx_returns_without_prompt_when_already_installed(monkeypatch, tmp_path):
    nginx = tmp_path / "nginx"
    nginx.write_text("#!/bin/sh\\n", encoding="utf-8")
    monkeypatch.setattr(core, "NGINX", str(nginx))
    monkeypatch.setattr("builtins.input", lambda _prompt: pytest.fail("unexpected prompt"))
    monkeypatch.setattr(core, "_run", lambda *args, **kwargs: pytest.fail("unexpected package operation"))

    assert core._ensure_nginx_for_automatic_setup() is False


def test_ensure_nginx_offers_install_and_starts_service(monkeypatch, tmp_path, capsys):
    nginx = tmp_path / "nginx"
    monkeypatch.setattr(core, "NGINX", str(nginx))
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command == [core.APT_GET, "install", "-y", "nginx"]:
            nginx.write_text("#!/bin/sh\\n", encoding="utf-8")

    monkeypatch.setattr(core, "_run", fake_run)

    assert core._ensure_nginx_for_automatic_setup() is True
    assert calls == [
        [core.APT_GET, "install", "-y", "nginx"],
        [core.SYSTEMCTL, "enable", "--now", "nginx"],
        [core.SYSTEMCTL, "is-active", "--quiet", "nginx"],
    ]
    output = capsys.readouterr().out
    assert "Nginx was installed, enabled, and started." in output
    assert "obtain a Let's Encrypt certificate" in output


def test_ensure_nginx_install_can_be_declined(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "NGINX", str(tmp_path / "nginx"))
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    monkeypatch.setattr(core, "_run", lambda *args, **kwargs: pytest.fail("must not install"))

    with pytest.raises(RuntimeError, match="Nginx installation was declined"):
        core._ensure_nginx_for_automatic_setup()


def test_tls_certificate_choice_uses_existing_paths(monkeypatch):
    answers = iter(["2", "/etc/letsencrypt/live/panel.example.com/fullchain.pem",
                    "/etc/letsencrypt/live/panel.example.com/privkey.pem"])
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or next(answers))

    paths = core._ask_tls_certificate_paths()

    assert paths == (
        "/etc/letsencrypt/live/panel.example.com/fullchain.pem",
        "/etc/letsencrypt/live/panel.example.com/privkey.pem",
    )
    assert prompts == [
        "Choose [1/2/3] (Enter = 1): ",
        "Full-chain certificate path: ",
        "Private key path: ",
    ]


def test_tls_certificate_new_choice_uses_certbot_and_checks_renewal(monkeypatch, capsys):
    monkeypatch.setattr(core, "_ensure_nginx_for_automatic_setup", lambda: True)
    monkeypatch.setattr(core, "obtain_certificate", lambda mode, host: (
        "/etc/letsencrypt/live/mihomo-sub-generator-0123456789ab/fullchain.pem",
        "/etc/letsencrypt/live/mihomo-sub-generator-0123456789ab/privkey.pem",
        "mihomo-sub-generator-0123456789ab",
    ))
    monkeypatch.setattr(core, "renewal_timer_status", lambda: (True, "snap.certbot.renew.timer"))
    monkeypatch.setattr("builtins.input", lambda _prompt: "1")

    paths = core._ask_tls_certificate_paths("domain", "panel.example.com")

    assert paths[0].endswith("/fullchain.pem")
    assert paths[1].endswith("/privkey.pem")
    assert "snap.certbot.renew.timer" in capsys.readouterr().out


def test_tls_certificate_choice_can_be_cancelled(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _prompt: "3")

    with pytest.raises(RuntimeError, match="HTTPS setup was cancelled"):
        core._ask_tls_certificate_paths()

def test_automatic_nginx_vhost_configures_even_after_installing_nginx(monkeypatch):
    expected = ("/etc/nginx/sites-available/mihomo-sub-generator.conf",
                "/etc/nginx/sites-enabled/mihomo-sub-generator.conf")
    calls = []
    monkeypatch.setattr(core, "_ensure_nginx_for_automatic_setup", lambda: True)
    monkeypatch.setattr(core, "apply_nginx_vhost", lambda *args, **kwargs: calls.append((args, kwargs)) or expected)

    assert core._configure_automatic_nginx_route(
        "ip", "192.0.2.10", 12345, "/secret/", "/etc/ssl/cert.pem", "/etc/ssl/key.pem"
    ) == expected
    assert calls[0][0] == ("ip", "192.0.2.10", 12345, "/secret/", "/etc/ssl/cert.pem", "/etc/ssl/key.pem")


def test_automatic_nginx_vhost_passes_previous_ownership_state(monkeypatch):
    expected = ("/etc/nginx/sites-available/mihomo-sub-generator.conf",
                "/etc/nginx/sites-enabled/mihomo-sub-generator.conf")
    previous = {"nginx_config_file": expected[0]}
    monkeypatch.setattr(core, "_ensure_nginx_for_automatic_setup", lambda: False)
    monkeypatch.setattr(core, "apply_nginx_vhost", lambda *args, **kwargs: expected)

    assert core._configure_automatic_nginx_route(
        "domain", "example.com", 12345, "/secret/", "/etc/ssl/cert.pem", "/etc/ssl/key.pem",
        previous=previous,
    ) == expected


def test_install_rejects_unknown_access_mode_before_preflight(monkeypatch, tmp_path):
    monkeypatch.setattr(
        core, "_preflight_for_apply",
        lambda: pytest.fail("preflight must not run for an invalid access mode"),
    )
    with pytest.raises(RuntimeError, match="Access mode must be ip or domain"):
        install(tmp_path, "admin.user", "a sufficiently long password", "other", "example.com")


def test_render_service_rejects_unsafe_root_path():
    for root_path in ("", "/", "/path with spaces", "/bad;command", "/short"):
        with pytest.raises(ValueError, match="Invalid application root path"):
            render_service(38127, root_path)


def test_main_action_menu_offers_install_remove_reinstall_and_exit(monkeypatch, capsys):
    answers = iter(["invalid", "1", "2", "3", "0"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    assert core._ask_action() == "install"
    assert core._ask_action() == "remove"
    assert core._ask_action() == "reinstall"
    assert core._ask_action() == "exit"
    output = capsys.readouterr().out
    assert "1) Install" in output
    assert "2) Remove" in output
    assert "3) Reinstall" in output


def test_remove_without_saved_installation_returns_to_main_menu(monkeypatch, capsys):
    answers = iter(["2", "0"])
    monkeypatch.setattr(core.sys, "argv", ["core", "--apply"])
    monkeypatch.setattr(core.os, "geteuid", lambda: 0)
    monkeypatch.setattr(core, "_installation_present", lambda: False)
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    assert core.main() == 0

    output = capsys.readouterr().out
    assert "No installation was detected." in output
    assert output.count("Mihomo Subscription Generator — Installation Manager") == 2
    assert "Exiting." in output


def test_install_with_existing_installation_returns_to_main_menu(monkeypatch, capsys):
    answers = iter(["1", "0"])
    monkeypatch.setattr(core.sys, "argv", ["core", "--apply"])
    monkeypatch.setattr(core.os, "geteuid", lambda: 0)
    monkeypatch.setattr(core, "_installation_present", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    assert core.main() == 0

    output = capsys.readouterr().out
    assert "An existing installation was detected. Choose 'Reinstall'" in output
    assert output.count("Mihomo Subscription Generator — Installation Manager") == 2
    assert "Exiting." in output


def test_reinstall_without_saved_installation_returns_to_main_menu(monkeypatch, capsys):
    answers = iter(["3", "0"])
    monkeypatch.setattr(core.sys, "argv", ["core", "--apply"])
    monkeypatch.setattr(core.os, "geteuid", lambda: 0)
    monkeypatch.setattr(core, "_installation_present", lambda: False)
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    assert core.main() == 0

    output = capsys.readouterr().out
    assert "No saved installation was detected. Choose 'Install' first." in output
    assert output.count("Mihomo Subscription Generator — Installation Manager") == 2
    assert "Exiting." in output


def test_reinstall_menu_offers_preserve_clean_and_back(monkeypatch, capsys):
    answers = iter(["x", "1", "2", "0"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    assert core._ask_reinstall_mode() == "preserve"
    assert core._ask_reinstall_mode() == "clean"
    assert core._ask_reinstall_mode() == "back"
    output = capsys.readouterr().out
    assert "Reinstall while preserving data" in output
    assert "Clean reinstall" in output


@pytest.mark.parametrize(
    ("answers", "expected_submenu"),
    [
        (["3", "0", "0"], "Reinstallation mode:"),
        (["2", "0", "0"], "Removal mode:"),
    ],
)
def test_back_from_lifecycle_submenu_returns_to_main_menu(
    monkeypatch, capsys, answers, expected_submenu
):
    responses = iter(answers)
    monkeypatch.setattr(core.sys, "argv", ["core", "--apply"])
    monkeypatch.setattr(core.os, "geteuid", lambda: 0)
    monkeypatch.setattr(core, "_installation_present", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: next(responses))

    assert core.main() == 0

    output = capsys.readouterr().out
    assert expected_submenu in output
    assert output.count("Mihomo Subscription Generator — Installation Manager") == 2
    assert "Exiting." in output


def test_fresh_environment_generates_independent_secrets():
    ui_path = "/AbCdEf0123456789AbCdEf0123456789/"
    first = core._fresh_environment("new-admin", "a sufficiently long password", 38127, ui_path)
    second = core._fresh_environment("new-admin", "a sufficiently long password", 38127, ui_path)
    assert first["APP_ADMIN_USERNAME"] == "new-admin"
    assert first["APP_ADMIN_PASSWORD"] == "a sufficiently long password"
    assert first["APP_BASE_PATH"] == ui_path.rstrip("/")
    for key in ("APP_SESSION_SECRET", "APP_CSRF_SECRET", "APP_ENCRYPTION_KEY",
                "APP_INTERNAL_SUBSCRIPTION_SECRET"):
        assert first[key] != second[key]


def test_removal_menu_offers_full_preserve_and_back(monkeypatch, capsys):
    answers = iter(["x", "1", "2", "0"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    assert core._ask_removal_mode() == "full"
    assert core._ask_removal_mode() == "preserve"
    assert core._ask_removal_mode() == "back"
    output = capsys.readouterr().out
    assert "Full removal" in output
    assert "Remove while preserving data" in output


def test_installation_presence_checks_all_managed_paths(monkeypatch, tmp_path):
    paths = [tmp_path / name for name in ("app", "state", "config", "unit", "state.json", "env")]
    monkeypatch.setattr(core, "INSTALL_DIR", paths[0])
    monkeypatch.setattr(core, "STATE_DIR", paths[1])
    monkeypatch.setattr(core, "CONFIG_DIR", paths[2])
    monkeypatch.setattr(core, "UNIT_FILE", paths[3])
    monkeypatch.setattr(core, "STATE_FILE", paths[4])
    monkeypatch.setattr(core, "ENV_FILE", paths[5])
    assert core._installation_present() is False
    paths[1].mkdir()
    assert core._installation_present() is True


def test_managed_unit_rejects_manual_changes(monkeypatch, tmp_path):
    unit_path = tmp_path / "mihomo-sub-generator.service"
    state = type("State", (), {
        "internal_port": 38127,
        "ui_path": "/AbCdEf0123456789AbCdEf0123456789/",
    })()
    unit_path.write_text(render_service(state.internal_port, state.ui_path.rstrip("/")) + "Environment=EXTRA=1\\n",
                         encoding="utf-8")
    unit_path.chmod(0o644)
    monkeypatch.setattr(core, "UNIT_FILE", unit_path)
    with pytest.raises(RuntimeError, match="differs from the installer-managed version"):
        core._validate_managed_unit(state)


def test_managed_unit_accepts_current_and_legacy_installer_versions(monkeypatch, tmp_path):
    unit_path = tmp_path / "mihomo-sub-generator.service"
    state = type("State", (), {
        "internal_port": 38127,
        "ui_path": "/AbCdEf0123456789AbCdEf0123456789/",
    })()
    expected = render_service(state.internal_port, state.ui_path.rstrip("/"))
    unit_path.write_text(expected, encoding="utf-8")
    unit_path.chmod(0o644)
    monkeypatch.setattr(core, "UNIT_FILE", unit_path)
    core._validate_managed_unit(state)
    unit_path.write_text(expected.replace(f" --root-path {state.ui_path.rstrip('/')}", ""), encoding="utf-8")
    core._validate_managed_unit(state)



def test_shared_application_deployment_preserves_templates_when_requested(monkeypatch, tmp_path):
    source = tmp_path / "source"
    (source / "app").mkdir(parents=True)
    (source / "templates").mkdir()
    (source / "app" / "main.py").write_text("new app", encoding="utf-8")
    (source / "templates" / "new.yaml").write_text("new template", encoding="utf-8")
    (source / "requirements.txt").write_text("example==1.0\n", encoding="utf-8")

    install_dir = tmp_path / "install"
    (install_dir / "templates").mkdir(parents=True)
    (install_dir / "templates" / "local.yaml").write_text("local template", encoding="utf-8")
    monkeypatch.setattr(core, "INSTALL_DIR", install_dir)
    monkeypatch.setattr(core.os, "chown", lambda *args, **kwargs: None)

    core._copy_application_source(source, replace_templates=False)

    assert (install_dir / "app" / "main.py").read_text(encoding="utf-8") == "new app"
    assert (install_dir / "templates" / "local.yaml").read_text(encoding="utf-8") == "local template"
    assert not (install_dir / "templates" / "new.yaml").exists()
    assert (install_dir / "requirements.txt").read_text(encoding="utf-8") == "example==1.0\n"


def test_shared_runtime_removal_keeps_templates_and_deletes_only_runtime(monkeypatch, tmp_path):
    install_dir = tmp_path / "install"
    for name in ("app", ".venv"):
        (install_dir / name).mkdir(parents=True)
        (install_dir / name / "payload").write_text("x", encoding="utf-8")
    (install_dir / "requirements.txt").write_text("example==1.0", encoding="utf-8")
    (install_dir / "templates").mkdir()
    (install_dir / "templates" / "local.yaml").write_text("keep", encoding="utf-8")
    monkeypatch.setattr(core, "INSTALL_DIR", install_dir)

    core._remove_runtime_payload()

    assert not (install_dir / "app").exists()
    assert not (install_dir / ".venv").exists()
    assert not (install_dir / "requirements.txt").exists()
    assert (install_dir / "templates" / "local.yaml").read_text(encoding="utf-8") == "keep"


def test_install_and_reinstall_share_service_activation_and_health_check(monkeypatch):
    calls = []
    monkeypatch.setattr(core, "_run", lambda command, **kwargs: calls.append((command, kwargs)))
    monkeypatch.setattr(core, "_check_local_health", lambda port: calls.append(("health", port)))

    core._activate_and_check_service(38127)

    assert [item[0] for item in calls] == [
        [core.SYSTEMCTL, "daemon-reload"],
        [core.SYSTEMCTL, "enable", "--now", f"{core.SERVICE_NAME}.service"],
        [core.SYSTEMCTL, "is-active", "--quiet", f"{core.SERVICE_NAME}.service"],
        "health",
    ]
    assert calls[-1] == ("health", 38127)

def test_shared_source_validation_requires_complete_deployment_payload(tmp_path, capsys):
    source = tmp_path / "source"
    (source / "app").mkdir(parents=True)
    (source / "app" / "main.py").write_text("app", encoding="utf-8")
    (source / "requirements.txt").write_text("example==1.0", encoding="utf-8")

    with pytest.raises(RuntimeError, match="templates/by_Lavrenov.yaml"):
        core._validate_source_tree(source)

    (source / "templates").mkdir()
    (source / "templates" / "by_Lavrenov.yaml").write_text("template", encoding="utf-8")
    assert core._validate_source_tree(source) == source.resolve()

    assert capsys.readouterr().out == ""




def test_service_account_cleanup_shares_user_and_group_removal(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(
        core.grp, "getgrnam", lambda name: type("Group", (), {})()
    )

    def fake_run(command, **kwargs):
        calls.append(command)
        return type("Result", (), {"returncode": 1})()

    monkeypatch.setattr(core.subprocess, "run", fake_run)

    core._remove_service_account(
        strict_user_removal=False, warn_group_removal=True
    )

    assert calls == [
        ["/usr/sbin/userdel", core.SERVICE_USER],
        ["/usr/sbin/groupdel", core.SERVICE_GROUP],
    ]
    assert "could not remove the now-unused group" in capsys.readouterr().out


def test_service_account_cleanup_can_require_user_removal(monkeypatch):
    calls = []
    monkeypatch.setattr(
        core, "_run",
        lambda command, **kwargs: calls.append(command),
    )
    monkeypatch.setattr(
        core.grp, "getgrnam", lambda name: type("Group", (), {})()
    )
    monkeypatch.setattr(
        core.subprocess, "run",
        lambda command, **kwargs: type("Result", (), {"returncode": 0})(),
    )

    core._remove_service_account(
        strict_user_removal=True, warn_group_removal=False
    )

    assert calls == [["/usr/sbin/userdel", core.SERVICE_USER]]



def test_atomic_write_text_calls_use_keyword_only_ownership_arguments():
    source = (core.Path(__file__).resolve().parents[1] / "scripts" / "installer" / "core.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "atomic_write_text"
    ]

    assert len(calls) == 3
    for call in calls:
        assert len(call.args) == 3
        assert {keyword.arg for keyword in call.keywords} >= {"uid", "gid"}
