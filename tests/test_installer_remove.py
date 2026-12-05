from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts.installer import remove
from scripts.installer.state import InstallState, save_state


def _state(access_mode: str = "ip") -> InstallState:
    return InstallState(
        schema_version=1,
        access_mode=access_mode,
        access_host="89.125.129.24" if access_mode == "ip" else "panel.example.com",
        internal_port=38127,
        ui_path="/abcdefghijklmnopqrstuvwxyz123456/",
        created_at="2026-12-05T10:00:00+00:00",
        nginx_default_site_disabled=(access_mode == "ip"),
    )


def test_remove_path_unlinks_symlink_without_following_target(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "keep").write_text("preserve")
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)

    remove._remove_path(link)

    assert not link.is_symlink()
    assert (target / "keep").read_text() == "preserve"


def test_removal_refuses_to_run_without_valid_install_state(monkeypatch, tmp_path):
    monkeypatch.setattr(remove, "STATE_FILE", tmp_path / "missing.json")
    with pytest.raises(RuntimeError, match="Installer state was not found"):
        remove.remove_installation(runner=lambda *args, **kwargs: pytest.fail("must not run commands"))


def test_full_removal_deletes_only_application_resources_and_restores_ip_default_site(
    monkeypatch, tmp_path
):
    install_dir = tmp_path / "opt" / remove.APP_NAME
    state_dir = tmp_path / "var" / "lib" / remove.APP_NAME
    config_dir = tmp_path / "etc" / remove.APP_NAME
    state_file = config_dir / "install.json"
    unit_file = tmp_path / "systemd" / f"{remove.APP_NAME}.service"
    renew_service = tmp_path / "systemd" / f"{remove.APP_NAME}-certbot-renew.service"
    renew_timer = tmp_path / "systemd" / f"{remove.APP_NAME}-certbot-renew.timer"
    deploy_hook = tmp_path / "usr" / "local" / "sbin" / f"{remove.APP_NAME}-cert-deploy"
    le_config = config_dir / "letsencrypt"
    le_work = state_dir / "letsencrypt-work"
    le_logs = state_dir / "letsencrypt-logs"
    webroot = tmp_path / "var" / "lib" / f"{remove.APP_NAME}-acme"
    nginx_dir = tmp_path / "nginx" / "conf.d"
    nginx_configs = (
        nginx_dir / "mihomo-sub-generator-ip.conf",
        nginx_dir / "mihomo-sub-generator-domain.conf",
    )
    default_link = tmp_path / "nginx" / "sites-enabled" / "default"
    default_target = tmp_path / "nginx" / "sites-available" / "default"

    for name, value in {
        "INSTALL_DIR": install_dir,
        "STATE_DIR": state_dir,
        "CONFIG_DIR": config_dir,
        "STATE_FILE": state_file,
        "UNIT_FILE": unit_file,
        "RENEW_SERVICE": renew_service,
        "RENEW_TIMER": renew_timer,
        "DEPLOY_HOOK": deploy_hook,
        "LE_CONFIG_DIR": le_config,
        "LE_WORK_DIR": le_work,
        "LE_LOGS_DIR": le_logs,
        "WEBROOT": webroot,
        "NGINX_CONFIGS": nginx_configs,
        "NGINX_CONFIG_DIR": nginx_dir,
        "DEFAULT_LINK": default_link,
        "DEFAULT_TARGET": default_target,
        "NGINX": str(tmp_path / "nginx-binary-not-installed"),
    }.items():
        monkeypatch.setattr(remove, name, value)

    for path in (install_dir, state_dir, config_dir, le_config, le_work, le_logs, webroot):
        path.mkdir(parents=True, exist_ok=True)
        (path / "payload").write_text("application data")

    save_state(state_file, _state("ip"))
    unit_file.parent.mkdir(parents=True, exist_ok=True)
    unit_file.write_text(
        f"[Service]\nUser={remove.APP_NAME}\nWorkingDirectory={install_dir}\n"
    )
    for path in nginx_configs:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Managed by mihomo-sub-generator. Do not edit.\nserver {}\n")
    for path in (renew_service, renew_timer, deploy_hook):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("managed")
    default_target.parent.mkdir(parents=True, exist_ok=True)
    default_target.write_text("stock nginx default")

    monkeypatch.setattr(remove.pwd, "getpwnam", lambda _name: (_ for _ in ()).throw(KeyError()))
    monkeypatch.setattr(remove.grp, "getgrnam", lambda _name: (_ for _ in ()).throw(KeyError()))
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    warnings = remove.remove_installation(runner=fake_run)

    assert warnings == []
    assert not install_dir.exists()
    assert not state_dir.exists()
    assert not config_dir.exists()
    assert not webroot.exists()
    assert not unit_file.exists()
    assert not renew_service.exists()
    assert not renew_timer.exists()
    assert not deploy_hook.exists()
    assert all(not path.exists() for path in nginx_configs)
    assert default_link.is_symlink()
    assert default_link.resolve() == default_target
    assert [remove.SYSTEMCTL, "disable", "--now", f"{remove.APP_NAME}.service"] in calls
    assert [remove.SYSTEMCTL, "disable", "--now", renew_timer.name] in calls
    assert [remove.SYSTEMCTL, "stop", renew_service.name] in calls
    assert [remove.SYSTEMCTL, "daemon-reload"] in calls


def test_removal_does_not_restore_default_site_for_domain_mode(monkeypatch, tmp_path):
    target = tmp_path / "default"
    target.write_text("default")
    monkeypatch.setattr(remove, "DEFAULT_TARGET", target)
    monkeypatch.setattr(remove, "DEFAULT_LINK", tmp_path / "enabled" / "default")
    assert remove._restore_default_site("domain", True) is False
    assert not (tmp_path / "enabled").exists()


def test_ip_default_site_is_not_restored_when_legacy_state_does_not_record_it(
    monkeypatch, tmp_path
):
    target = tmp_path / "default"
    target.write_text("default")
    monkeypatch.setattr(remove, "DEFAULT_TARGET", target)
    monkeypatch.setattr(remove, "DEFAULT_LINK", tmp_path / "enabled" / "default")
    assert remove._restore_default_site("ip", None) is False
    assert not (tmp_path / "enabled").exists()
