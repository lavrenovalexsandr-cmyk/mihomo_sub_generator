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



def test_access_mode_menu_accepts_domain(monkeypatch, capsys):
    answers = iter(["2", "panel.example.com"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(core, "check_target", lambda domain, ip: type("Check", (), {"ok": True})())
    monkeypatch.setattr(core, "detect_public_ipv4", lambda: None)
    mode, host = core._ask_access_target()
    output = capsys.readouterr().out
    assert "1) IP address" in output
    assert "2) Domain name" in output
    assert mode == "domain"
    assert host == "panel.example.com"


def test_access_mode_prompt_accepts_ip_literal(monkeypatch):
    answers = iter(["IP", "89.125.129.24"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(core, "detect_public_ipv4", lambda: None)
    mode, host = core._ask_access_target()
    assert mode == "ip"
    assert host == "89.125.129.24"


def test_access_mode_prompt_accepts_ip_only(monkeypatch):
    answers = iter(["IP only", "89.125.129.24"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(core, "detect_public_ipv4", lambda: None)
    mode, host = core._ask_access_target()
    assert mode == "ip"
    assert host == "89.125.129.24"

def test_access_mode_prompt_prefills_and_accepts_detected_ip(monkeypatch, capsys):
    answers = iter(["1", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(core, "detect_public_ipv4", lambda: "89.125.129.24")

    mode, host = core._ask_access_target()

    assert (mode, host) == ("ip", "89.125.129.24")
    assert "Detected VPS public IPv4: 89.125.129.24" in capsys.readouterr().out


def test_access_mode_domain_mismatch_requires_confirmation(monkeypatch):
    answers = iter(["2", "panel.example.com", "y"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(core, "check_target", lambda domain, ip: type("Check", (), {"ok": True, "detail": ""})())
    monkeypatch.setattr(core, "detect_public_ipv4", lambda: "89.125.129.24")
    monkeypatch.setattr(
        core, "check_domain_matches_ip",
        lambda domain, ip: type("Check", (), {"ok": False, "detail": "DNS does not match"})(),
    )

    assert core._ask_access_target() == ("domain", "panel.example.com")


def test_access_mode_domain_mismatch_can_be_declined(monkeypatch):
    answers = iter(["2", "panel.example.com", "n", "2", "panel.example.com", "y"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(core, "check_target", lambda domain, ip: type("Check", (), {"ok": True, "detail": ""})())
    monkeypatch.setattr(core, "detect_public_ipv4", lambda: "89.125.129.24")
    monkeypatch.setattr(
        core, "check_domain_matches_ip",
        lambda domain, ip: type("Check", (), {"ok": False, "detail": "DNS does not match"})(),
    )
    assert core._ask_access_target() == ("domain", "panel.example.com")


def test_admin_username_validation():
    assert validate_admin_username("admin.user-1") == "admin.user-1"
    for value in ("ab", "bad name", "admin;id", "user/name"):
        with pytest.raises(ValueError):
            validate_admin_username(value)


def test_admin_password_validation():
    password = "correct horse battery"
    assert validate_admin_password(password) == password
    assert validate_admin_password("123456") == "123456"
    for value in ("12345", "line\nbreak", "nul\x00value"):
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

def _read_umask():
    current = __import__("os").umask(0)
    __import__("os").umask(current)
    return current


def test_virtual_environment_creation_temporarily_relaxes_umask(monkeypatch, tmp_path):
    import os

    observed = {}
    original_umask = os.umask(0o077)
    monkeypatch.setattr(core, "INSTALL_DIR", tmp_path / "install")

    class FakeEnvBuilder:
        def __init__(self, **kwargs):
            observed["builder_options"] = kwargs

        def create(self, path):
            observed["venv_umask"] = _read_umask()
            observed["venv_path"] = path

    monkeypatch.setattr(core.venv, "EnvBuilder", FakeEnvBuilder)

    def fake_run(command, **kwargs):
        observed["pip_umask"] = _read_umask()
        observed["pip_command"] = command
        observed["pip_timeout"] = kwargs.get("timeout")

    monkeypatch.setattr(core, "_run", fake_run)

    try:
        core._create_virtual_environment()
        venv_dir = tmp_path / "install" / ".venv"
        assert observed["venv_umask"] == 0o022
        assert observed["pip_umask"] == 0o022
        assert observed["builder_options"] == {"with_pip": True, "clear": False, "symlinks": True}
        assert observed["venv_path"] == venv_dir
        assert observed["pip_command"] == [
            str(venv_dir / "bin" / "pip"), "install", "--disable-pip-version-check",
            "-r", str(tmp_path / "install" / "requirements.txt"),
        ]
        assert observed["pip_timeout"] == 900
        assert _read_umask() == 0o077
    finally:
        os.umask(original_umask)


def test_virtual_environment_permissions_allow_service_user_traversal(monkeypatch, tmp_path):
    import os

    install_dir = tmp_path / "install"
    install_dir.mkdir()
    monkeypatch.setattr(core, "INSTALL_DIR", install_dir)
    monkeypatch.setattr(core, "_run", lambda *args, **kwargs: None)

    original_umask = os.umask(0o077)
    try:
        core._create_virtual_environment()

        venv_dir = install_dir / ".venv"
        bin_dir = venv_dir / "bin"
        pip = bin_dir / "pip"
        site_packages = next((venv_dir / "lib").glob("python*/site-packages"))

        assert venv_dir.stat().st_mode & 0o777 == 0o755
        assert bin_dir.stat().st_mode & 0o777 == 0o755
        assert site_packages.stat().st_mode & 0o777 == 0o755
        assert pip.stat().st_mode & 0o111
        assert os.access(pip, os.X_OK)
        assert _read_umask() == 0o077
    finally:
        os.umask(original_umask)


def test_virtual_environment_creation_restores_umask_after_failure(monkeypatch, tmp_path):
    import os

    original_umask = os.umask(0o077)
    monkeypatch.setattr(core, "INSTALL_DIR", tmp_path / "install")

    class FakeEnvBuilder:
        def __init__(self, **kwargs):
            pass

        def create(self, path):
            assert _read_umask() == 0o022

    monkeypatch.setattr(core.venv, "EnvBuilder", FakeEnvBuilder)

    def fail_pip(*args, **kwargs):
        assert _read_umask() == 0o022
        raise RuntimeError("simulated pip failure")

    monkeypatch.setattr(core, "_run", fail_pip)
    try:
        with pytest.raises(RuntimeError, match="simulated pip failure"):
            core._create_virtual_environment()
        assert _read_umask() == 0o077
    finally:
        os.umask(original_umask)


def test_install_rejects_unknown_access_mode_before_preflight(monkeypatch, tmp_path):
    monkeypatch.setattr(
        core, "_preflight_for_apply",
        lambda: pytest.fail("preflight must not run for an invalid access mode"),
    )
    with pytest.raises(RuntimeError, match="Access mode must be ip or domain"):
        install(tmp_path, "admin.user", "a sufficiently long password", "other", "example.com")


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("1", "automatic"), ("automatic", "automatic"), ("", "skip"),
     ("2", "skip"), ("skip", "skip"), ("3", "cancel"), ("q", "cancel")],
)
def test_web_setup_menu_choices(monkeypatch, capsys, answer, expected):
    monkeypatch.setattr("builtins.input", lambda _prompt: answer)

    assert core._ask_web_setup() == expected

    output = capsys.readouterr().out
    assert "Configure a dedicated Nginx HTTPS virtual host" in output
    assert "Skip web-server configuration" in output


def test_web_setup_menu_reprompts_after_invalid_choice(monkeypatch, capsys):
    answers = iter(["invalid", "2"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    assert core._ask_web_setup() == "skip"
    captured = capsys.readouterr()
    assert "Invalid choice" in captured.err


@pytest.mark.parametrize(("answer", "expected"), [("", True), ("y", True), ("n", False), ("cancel", False)])
def test_https_failure_fallback_choice(monkeypatch, answer, expected):
    monkeypatch.setattr(core, "ask", lambda _prompt: answer)

    assert core._ask_continue_without_public_access(RuntimeError("simulated TLS failure")) is expected


def test_manual_proxy_instructions_include_secret_path_and_loopback_proxy(capsys):
    port = 38127
    ui_path = "/AbCdEf0123456789AbCdEf0123456789/"

    core._manual_proxy_instructions(port, ui_path)

    output = capsys.readouterr().out
    assert f"location = {ui_path.rstrip('/')} {{" in output
    assert f"location ^~ {ui_path} {{" in output
    assert f"proxy_pass http://127.0.0.1:{port};" in output
    assert "proxy_set_header X-Forwarded-Proto https;" in output
    assert "nginx -t" in output
    assert "reload Nginx" in output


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


def test_unified_menu_returns_install_action(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _prompt: "1")

    assert core._run_menu("Main menu", core.MAIN_MENU) == "install"
    assert "1) Install" in capsys.readouterr().out


def test_unified_menu_navigates_into_submenu_and_back(monkeypatch, capsys):
    answers = iter(["2", "0", "1"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    assert core._run_menu("Main menu", core.MAIN_MENU) == "install"
    output = capsys.readouterr().out
    assert "Reinstall" in output
    assert "0) Back" in output


def test_unified_menu_returns_full_removal_action_from_submenu(monkeypatch):
    answers = iter(["3", "1"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    assert core._run_menu("Main menu", core.MAIN_MENU) == "remove_full"


def test_unified_menu_exits_from_nested_menu(monkeypatch):
    answers = iter(["2", "q"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    assert core._run_menu("Main menu", core.MAIN_MENU) == "exit"


def test_unified_menu_handles_invalid_choice_and_full_reinstall_is_available(monkeypatch, capsys):
    answers = iter(["invalid", "2", "0", "1"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    assert core._run_menu("Main menu", core.MAIN_MENU) == "install"
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "Invalid choice" in output
    assert "Full reinstall" in output
    assert "[not implemented]" not in output


def test_partial_removal_menu_item_is_implemented():
    remove_menu = next(item for item in core.MAIN_MENU if item.label == "Remove")
    partial = next(item for item in remove_menu.children if item.action == "remove_partial")
    assert partial.implemented


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("1,3", {core.RemovalComponent.APPLICATION_FILES, core.RemovalComponent.APPLICATION_DATA}),
        ("2, 5", {core.RemovalComponent.APPLICATION_SERVICE, core.RemovalComponent.NGINX_CONFIG}),
        ("6,5,6", {core.RemovalComponent.LETS_ENCRYPT, core.RemovalComponent.NGINX_CONFIG}),
    ],
)
def test_partial_removal_selection_parses_component_numbers(monkeypatch, answer, expected):
    monkeypatch.setattr(core, "ask", lambda _prompt: answer)
    selection = core._ask_partial_removal_selection()
    assert selection.components == frozenset(expected)


def test_partial_removal_selection_can_be_cancelled(monkeypatch, capsys):
    monkeypatch.setattr(core, "ask", lambda _prompt: "q")
    assert core._ask_partial_removal_selection() is None
    assert "cancelled" in capsys.readouterr().out.lower()


def test_partial_removal_selection_reprompts_after_invalid_input(monkeypatch, capsys):
    answers = iter(["1,,3", "0", "1,3"])
    monkeypatch.setattr(core, "ask", lambda _prompt: next(answers))
    selection = core._ask_partial_removal_selection()
    assert selection.components == frozenset({
        core.RemovalComponent.APPLICATION_FILES,
        core.RemovalComponent.APPLICATION_DATA,
    })
    assert "Invalid selection" in capsys.readouterr().err


def test_partial_removal_requires_exact_confirmation_before_execution(monkeypatch, capsys):
    from types import SimpleNamespace

    monkeypatch.setattr(core, "_installation_present", lambda: True)
    monkeypatch.setattr(
        core, "_ask_partial_removal_selection",
        lambda: core.RemovalSelection(frozenset({core.RemovalComponent.APPLICATION_DATA})),
    )
    validated = SimpleNamespace(plan=SimpleNamespace())
    monkeypatch.setattr(core, "validate_removal_selection", lambda selection: validated)
    monkeypatch.setattr(core, "format_removal_preview", lambda value: "PREVIEW")
    monkeypatch.setattr(core, "ask", lambda _prompt: "REMOVE")
    monkeypatch.setattr(
        core, "execute_application_removal",
        lambda value: pytest.fail("executor must not run without exact confirmation"),
    )

    core._run_partial_removal()

    output = capsys.readouterr().out
    assert "PREVIEW" in output
    assert "no changes were made" in output


def test_partial_removal_executes_only_after_exact_confirmation(monkeypatch, capsys):
    from types import SimpleNamespace

    monkeypatch.setattr(core, "_installation_present", lambda: True)
    selection = core.RemovalSelection(frozenset({core.RemovalComponent.APPLICATION_DATA}))
    monkeypatch.setattr(core, "_ask_partial_removal_selection", lambda: selection)
    validated = SimpleNamespace(plan=SimpleNamespace())
    monkeypatch.setattr(core, "validate_removal_selection", lambda value: validated)
    monkeypatch.setattr(core, "format_removal_preview", lambda value: "PREVIEW")
    monkeypatch.setattr(core, "ask", lambda _prompt: "REMOVE SELECTED")
    report = SimpleNamespace(
        removed_resources=("sqlite_database", "generated_files"),
        preserved_resources=("application_files",),
        warnings=(),
        errors=(),
        completed=True,
    )
    calls = []
    monkeypatch.setattr(
        core, "execute_application_removal",
        lambda value: calls.append(value) or report,
    )

    core._run_partial_removal()

    assert calls == [validated]
    output = capsys.readouterr().out
    assert "sqlite_database" in output
    assert "Partial removal completed." in output


def test_partial_removal_validation_failure_never_executes(monkeypatch, capsys):
    monkeypatch.setattr(core, "_installation_present", lambda: True)
    monkeypatch.setattr(
        core, "_ask_partial_removal_selection",
        lambda: core.RemovalSelection(frozenset({core.RemovalComponent.LETS_ENCRYPT})),
    )
    monkeypatch.setattr(
        core, "validate_removal_selection",
        lambda selection: (_ for _ in ()).throw(ValueError("select both components")),
    )
    monkeypatch.setattr(
        core, "execute_application_removal",
        lambda value: pytest.fail("executor must not run after validation failure"),
    )

    core._run_partial_removal()

    assert "select both components" in capsys.readouterr().err



def test_partial_removal_selection_includes_optional_system_account(monkeypatch):
    monkeypatch.setattr(core, "ask", lambda _prompt: "1,3,4,5,6,7")
    selection = core._ask_partial_removal_selection()
    assert selection.components == frozenset({
        core.RemovalComponent.APPLICATION_FILES,
        core.RemovalComponent.APPLICATION_DATA,
        core.RemovalComponent.APPLICATION_CONFIG,
        core.RemovalComponent.NGINX_CONFIG,
        core.RemovalComponent.LETS_ENCRYPT,
        core.RemovalComponent.SYSTEM_ACCOUNT,
    })


def test_partial_removal_menu_explains_account_removal_requirements(monkeypatch, capsys):
    monkeypatch.setattr(core, "ask", lambda _prompt: "q")
    core._ask_partial_removal_selection()
    output = capsys.readouterr().out
    assert "system user and private group" in output
    assert "all managed components" in output



def test_full_and_partial_reinstall_menu_items_are_implemented_separately():
    reinstall_menu = next(item for item in core.MAIN_MENU if item.label == "Reinstall")
    full = next(item for item in reinstall_menu.children if item.action == "reinstall_full")
    partial = next(item for item in reinstall_menu.children if item.action == "reinstall_partial")

    assert full.implemented
    assert partial.implemented
    assert "preserve data" in full.label.lower()
    assert "preserve data" in partial.label.lower()


def test_partial_reinstall_requires_exact_confirmation_before_execution(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setattr(core, "_installation_present", lambda: True)
    validated = SimpleNamespace(state=SimpleNamespace(internal_port=38127))
    monkeypatch.setattr(core, "resolve_reinstall_preflight", lambda _source: validated)
    monkeypatch.setattr(core, "ask", lambda _prompt: "yes")
    monkeypatch.setattr(
        core, "execute_partial_reinstall",
        lambda _value: pytest.fail("reinstall must not run without exact confirmation"),
    )

    core._run_partial_reinstall(tmp_path)

    output = capsys.readouterr().out
    assert "SQLite database" in output
    assert "app.env" in output
    assert "no changes were made" in output


def test_partial_reinstall_executes_after_exact_confirmation(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setattr(core, "_installation_present", lambda: True)
    validated = SimpleNamespace(state=SimpleNamespace(internal_port=38127))
    monkeypatch.setattr(core, "resolve_reinstall_preflight", lambda _source: validated)
    monkeypatch.setattr(core, "ask", lambda _prompt: "REINSTALL")
    result = SimpleNamespace(
        preserved=("SQLite database", "app.env secrets"),
        warnings=("rollback copy cleanup warning",),
    )
    calls = []
    monkeypatch.setattr(
        core, "execute_partial_reinstall",
        lambda value: calls.append(value) or result,
    )

    core._run_partial_reinstall(tmp_path)

    assert calls == [validated]
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "Partial Reinstall completed" in output
    assert "SQLite database" in output



def test_unified_menu_returns_partial_reinstall_action(monkeypatch):
    answers = iter(["2", "2"])
    monkeypatch.setattr(core, "ask", lambda _prompt: next(answers))

    assert core._run_menu("Main menu", core.MAIN_MENU) == "reinstall_partial"




def test_full_reinstall_requires_exact_confirmation_before_execution(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setattr(core, "_installation_present", lambda: True)
    validated = SimpleNamespace(
        application=SimpleNamespace(state=SimpleNamespace(internal_port=38127)),
        install_python_venv=False,
        managed_nginx_config=None,
        certbot_renewal_configured=False,
    )
    monkeypatch.setattr(core, "resolve_full_reinstall_preflight", lambda _source: validated)
    prompts = []
    monkeypatch.setattr(core, "ask", lambda prompt: prompts.append(prompt) or "REINSTALL")
    monkeypatch.setattr(
        core, "execute_full_reinstall",
        lambda _value: pytest.fail("full reinstall must require exact confirmation"),
    )

    core._run_full_reinstall(tmp_path)

    output = capsys.readouterr().out
    assert prompts and "FULL REINSTALL" in prompts[0]
    assert "SQLite database" in output
    assert "app.env" in output
    assert "no changes were made" in output


def test_full_reinstall_executes_after_exact_confirmation(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setattr(core, "_installation_present", lambda: True)
    validated = SimpleNamespace(
        application=SimpleNamespace(state=SimpleNamespace(internal_port=38127)),
        install_python_venv=True,
        managed_nginx_config=None,
        certbot_renewal_configured=True,
    )
    monkeypatch.setattr(core, "resolve_full_reinstall_preflight", lambda _source: validated)
    monkeypatch.setattr(core, "ask", lambda _prompt: "FULL REINSTALL")
    result = SimpleNamespace(
        preserved=("SQLite database", "app.env secrets"),
        repaired=("python3-venv installed",),
        warnings=(),
    )
    calls = []
    monkeypatch.setattr(
        core, "execute_full_reinstall",
        lambda value: calls.append(value) or result,
    )

    core._run_full_reinstall(tmp_path)

    assert calls == [validated]
    output = capsys.readouterr().out
    assert "Full Reinstall completed" in output
    assert "python3-venv installed" in output
    assert "Certbot renewal service, timer" in output


def test_unified_menu_returns_full_reinstall_action(monkeypatch):
    answers = iter(["2", "1"])
    monkeypatch.setattr(core, "ask", lambda _prompt: next(answers))

    assert core._run_menu("Main menu", core.MAIN_MENU) == "reinstall_full"
