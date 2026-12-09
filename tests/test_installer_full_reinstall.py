from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.installer import full_reinstall


def _completed(command, code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(command, code, stdout, stderr)


def _app(state=None):
    return SimpleNamespace(
        state=state or SimpleNamespace(nginx_config_file=None, internal_port=38127, access_host="example.com", ui_path="/AbCdEf0123456789AbCdEf0123456789/"),
    )


def test_full_preflight_is_read_only_and_marks_missing_ensurepip_for_repair(
    monkeypatch, tmp_path
):
    apt = tmp_path / "apt-get"
    apt.write_text("apt")
    apt.chmod(0o755)
    monkeypatch.setattr(full_reinstall, "APT_GET", str(apt))
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if command[1:3] == ["-m", "ensurepip"]:
            return _completed(command, 1, stderr="No module named ensurepip")
        return _completed(command)

    validated = full_reinstall.resolve_full_reinstall_preflight(
        tmp_path,
        runner=runner,
        application_preflight=lambda _source: _app(),
        python_executable="/usr/bin/python3",
    )

    assert validated.install_python_venv
    assert validated.managed_nginx_config is None
    assert not validated.certbot_renewal_configured
    assert calls == [["/usr/bin/python3", "-m", "ensurepip", "--version"]]
    assert apt.read_text() == "apt"


def test_full_preflight_does_not_schedule_apt_changes_when_ensurepip_works(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(full_reinstall, "APT_GET", "/missing/apt-get")

    validated = full_reinstall.resolve_full_reinstall_preflight(
        tmp_path,
        runner=lambda command, **kwargs: _completed(command),
        application_preflight=lambda _source: _app(),
        python_executable="/usr/bin/python3",
    )

    assert not validated.install_python_venv


def test_full_preflight_validates_managed_nginx_without_modifying_it(
    monkeypatch, tmp_path
):
    nginx_dir = tmp_path / "nginx" / "conf.d"
    nginx_dir.mkdir(parents=True)
    config = nginx_dir / "mihomo-sub-generator-domain.conf"
    config.write_text("# Managed by mihomo-sub-generator. Do not edit.\nserver_name example.com;\\nlocation /AbCdEf0123456789AbCdEf0123456789/ { proxy_pass http://127.0.0.1:38127; }\n")
    nginx = tmp_path / "nginx-bin"
    nginx.write_text("nginx")
    nginx.chmod(0o755)
    monkeypatch.setattr(full_reinstall, "NGINX_CONFIG_DIR", nginx_dir)
    monkeypatch.setattr(full_reinstall, "NGINX", str(nginx))
    monkeypatch.setattr(
        full_reinstall, "MANAGED_MARKER",
        "# Managed by mihomo-sub-generator. Do not edit.",
    )
    calls = []

    validated = full_reinstall.resolve_full_reinstall_preflight(
        tmp_path,
        runner=lambda command, **kwargs: calls.append(command) or _completed(command),
        application_preflight=lambda _source: _app(
            SimpleNamespace(nginx_config_file=str(config), internal_port=38127, access_host="example.com", ui_path="/AbCdEf0123456789AbCdEf0123456789/")
        ),
        python_executable="/usr/bin/python3",
    )

    assert validated.managed_nginx_config == config
    assert calls == [
        ["/usr/bin/python3", "-m", "ensurepip", "--version"],
        [str(nginx), "-t"],
    ]
    assert config.read_text().startswith("# Managed by")


def test_full_preflight_refuses_invalid_nginx_configuration(monkeypatch, tmp_path):
    nginx_dir = tmp_path / "nginx" / "conf.d"
    nginx_dir.mkdir(parents=True)
    config = nginx_dir / "mihomo-sub-generator-ip.conf"
    config.write_text("# Managed by mihomo-sub-generator. Do not edit.\nserver_name example.com;\nlocation /AbCdEf0123456789AbCdEf0123456789/ { proxy_pass http://127.0.0.1:38127; }\n")
    nginx = tmp_path / "nginx-bin"
    nginx.write_text("nginx")
    nginx.chmod(0o755)
    monkeypatch.setattr(full_reinstall, "NGINX_CONFIG_DIR", nginx_dir)
    monkeypatch.setattr(full_reinstall, "NGINX", str(nginx))

    with pytest.raises(RuntimeError, match="Existing Nginx configuration is invalid"):
        full_reinstall.resolve_full_reinstall_preflight(
            tmp_path,
            runner=lambda command, **kwargs: (
                _completed(command) if command[1:3] == ["-m", "ensurepip"]
                else _completed(command, 1, stderr="syntax error")
            ),
            application_preflight=lambda _source: _app(
                SimpleNamespace(nginx_config_file=str(config), internal_port=38127, access_host="example.com", ui_path="/AbCdEf0123456789AbCdEf0123456789/")
            ),
            python_executable="/usr/bin/python3",
        )


def test_full_preflight_refuses_incomplete_certbot_renewal_units(
    monkeypatch, tmp_path
):
    service = tmp_path / "renew.service"
    timer = tmp_path / "renew.timer"
    service.write_text("[Service]\n")
    monkeypatch.setattr(full_reinstall, "RENEW_SERVICE", service)
    monkeypatch.setattr(full_reinstall, "RENEW_TIMER", timer)

    with pytest.raises(RuntimeError, match="installation is incomplete"):
        full_reinstall.resolve_full_reinstall_preflight(
            tmp_path,
            runner=lambda command, **kwargs: _completed(command),
            application_preflight=lambda _source: _app(),
            python_executable="/usr/bin/python3",
        )


def test_full_preflight_refuses_missing_certbot_used_by_renewal_timer(
    monkeypatch, tmp_path
):
    service = tmp_path / "renew.service"
    timer = tmp_path / "renew.timer"
    service.write_text("[Service]\nExecStart=/opt/mihomo-sub-generator/certbot/bin/certbot renew\n")
    timer.write_text("[Timer]\nOnCalendar=daily\n")
    certbot_root = tmp_path / "certbot"
    monkeypatch.setattr(full_reinstall, "RENEW_SERVICE", service)
    monkeypatch.setattr(full_reinstall, "RENEW_TIMER", timer)
    monkeypatch.setattr(full_reinstall, "CERTBOT_VENV", certbot_root)

    with pytest.raises(RuntimeError, match="executable is missing"):
        full_reinstall.resolve_full_reinstall_preflight(
            tmp_path,
            runner=lambda command, **kwargs: _completed(command),
            application_preflight=lambda _source: _app(),
            python_executable="/usr/bin/python3",
        )


def test_full_execution_installs_only_missing_venv_prerequisite_then_reuses_transaction(
    monkeypatch, tmp_path
):
    apt = tmp_path / "apt-get"
    apt.write_text("apt")
    monkeypatch.setattr(full_reinstall, "APT_GET", str(apt))
    calls = []
    app_preflight = object()
    validated = full_reinstall.FullReinstallPreflight(
        application=app_preflight,
        install_python_venv=True,
        managed_nginx_config=None,
        certbot_renewal_configured=False,
    )
    partial_result = SimpleNamespace(
        preserved=("SQLite database", "app.env", "certificates"),
        warnings=("rollback copy cleanup warning",),
    )
    partial_calls = []

    def runner(command, **kwargs):
        calls.append(command)
        return _completed(command)

    def partial_executor(value, **kwargs):
        partial_calls.append((value, kwargs))
        return partial_result

    result = full_reinstall.execute_full_reinstall(
        validated,
        runner=runner,
        partial_executor=partial_executor,
        env_builder=object,
    )

    assert calls == [
        [str(apt), "update"],
        [str(apt), "install", "-y", "python3-venv"],
    ]
    assert partial_calls == [(app_preflight, {"runner": runner, "env_builder": object})]
    assert result.preserved == partial_result.preserved
    assert result.repaired == (
        "python3-venv (installed because virtualenv support was missing)",
    )
    assert result.warnings == partial_result.warnings


def test_full_execution_does_not_run_apt_when_prerequisite_is_present():
    validated = full_reinstall.FullReinstallPreflight(
        application="application",
        install_python_venv=False,
        managed_nginx_config=None,
        certbot_renewal_configured=False,
    )
    result = full_reinstall.execute_full_reinstall(
        validated,
        runner=lambda *_args, **_kwargs: pytest.fail("APT must not run"),
        partial_executor=lambda value, **kwargs: SimpleNamespace(
            preserved=("all user data",), warnings=()
        ),
    )
    assert result.repaired == ()
    assert result.preserved == ("all user data",)


def test_full_execution_stops_before_reinstall_when_apt_repair_fails(monkeypatch):
    monkeypatch.setattr(full_reinstall, "APT_GET", "/usr/bin/apt-get")
    validated = full_reinstall.FullReinstallPreflight(
        application="application",
        install_python_venv=True,
        managed_nginx_config=None,
        certbot_renewal_configured=False,
    )
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        return _completed(command, 1, stderr="apt failed")

    with pytest.raises(RuntimeError, match="APT index update failed"):
        full_reinstall.execute_full_reinstall(
            validated,
            runner=runner,
            partial_executor=lambda *_args, **_kwargs: pytest.fail(
                "application reinstall must not start after APT failure"
            ),
        )
    assert calls == [["/usr/bin/apt-get", "update"]]



def test_full_preflight_rejects_unrelated_python_probe_failure(tmp_path):
    with pytest.raises(RuntimeError, match="Could not verify Python virtualenv support"):
        full_reinstall.resolve_full_reinstall_preflight(
            tmp_path,
            runner=lambda command, **kwargs: _completed(
                command, 1, stderr="permission denied"
            ),
            application_preflight=lambda _source: _app(),
            python_executable="/usr/bin/python3",
        )


def test_full_preflight_accepts_intact_certbot_renewal_integration(
    monkeypatch, tmp_path
):
    service = tmp_path / "renew.service"
    timer = tmp_path / "renew.timer"
    certbot_root = tmp_path / "certbot"
    certbot = certbot_root / "bin" / "certbot"
    certbot.parent.mkdir(parents=True)
    certbot.write_text("#!/bin/sh\\necho certbot 5.4\\n")
    certbot.chmod(0o755)
    service.write_text(f"[Service]\\nExecStart={certbot} renew --quiet\\n")
    timer.write_text("[Timer]\\nOnCalendar=daily\\n")
    le_config = tmp_path / "letsencrypt"
    le_work = tmp_path / "letsencrypt-work"
    le_logs = tmp_path / "letsencrypt-logs"
    webroot = tmp_path / "acme"
    for directory in (le_config, le_work, le_logs, webroot):
        directory.mkdir()
    lineage = le_config / "live" / "example.com"
    lineage.mkdir(parents=True)
    (lineage / "fullchain.pem").write_text("certificate")
    (lineage / "privkey.pem").write_text("private key")
    deploy_hook = tmp_path / "cert-deploy"
    deploy_hook.write_text("#!/bin/sh\\nexit 0\\n")
    deploy_hook.chmod(0o755)
    monkeypatch.setattr(full_reinstall, "RENEW_SERVICE", service)
    monkeypatch.setattr(full_reinstall, "RENEW_TIMER", timer)
    monkeypatch.setattr(full_reinstall, "CERTBOT_VENV", certbot_root)
    monkeypatch.setattr(full_reinstall, "LE_CONFIG_DIR", le_config)
    monkeypatch.setattr(full_reinstall, "LE_WORK_DIR", le_work)
    monkeypatch.setattr(full_reinstall, "LE_LOGS_DIR", le_logs)
    monkeypatch.setattr(full_reinstall, "WEBROOT", webroot)
    monkeypatch.setattr(full_reinstall, "DEPLOY_HOOK", deploy_hook)

    validated = full_reinstall.resolve_full_reinstall_preflight(
        tmp_path,
        runner=lambda command, **kwargs: _completed(command),
        application_preflight=lambda _source: _app(),
        python_executable="/usr/bin/python3",
    )

    assert validated.certbot_renewal_configured
    assert service.read_text().startswith("[Service]")
    assert timer.read_text().startswith("[Timer]")


def test_full_execution_reports_additive_package_if_application_refresh_fails(
    monkeypatch
):
    monkeypatch.setattr(full_reinstall, "APT_GET", "/usr/bin/apt-get")
    validated = full_reinstall.FullReinstallPreflight(
        application="application",
        install_python_venv=True,
        managed_nginx_config=None,
        certbot_renewal_configured=False,
    )

    def runner(command, **kwargs):
        return _completed(command)

    with pytest.raises(RuntimeError, match="remains installed"):
        full_reinstall.execute_full_reinstall(
            validated,
            runner=runner,
            partial_executor=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                RuntimeError("application transaction failed")
            ),
        )
