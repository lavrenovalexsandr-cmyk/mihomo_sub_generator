from __future__ import annotations

import subprocess

import pytest

from scripts.installer import (
    remove,
    removal_executor,
    removal_ops,
    removal_ownership,
    removal_preflight,
)
from scripts.installer.nginx_config import MANAGED_MARKER
from scripts.installer.state import InstallState, save_state


def _state() -> InstallState:
    return InstallState(
        schema_version=1,
        access_mode="ip",
        access_host="89.125.129.24",
        internal_port=38127,
        ui_path="/abcdefghijklmnopqrstuvwxyz123456/",
        created_at="2026-12-05T10:00:00+00:00",
    )


def _patch_paths(monkeypatch, tmp_path):
    install_dir = tmp_path / "opt" / "mihomo-sub-generator"
    state_dir = tmp_path / "var" / "lib" / "mihomo-sub-generator"
    config_dir = tmp_path / "etc" / "mihomo-sub-generator"
    systemd_dir = tmp_path / "systemd"
    nginx_dir = tmp_path / "nginx" / "conf.d"
    webroot = tmp_path / "var" / "lib" / "mihomo-sub-generator-acme"
    hook = tmp_path / "usr" / "local" / "sbin" / "mihomo-sub-generator-cert-deploy"
    paths = {
        "INSTALL_DIR": install_dir,
        "STATE_DIR": state_dir,
        "CONFIG_DIR": config_dir,
        "STATE_FILE": config_dir / "install.json",
        "ENV_FILE": config_dir / "app.env",
        "UNIT_FILE": systemd_dir / "mihomo-sub-generator.service",
        "RENEW_SERVICE": systemd_dir / "mihomo-sub-generator-certbot-renew.service",
        "RENEW_TIMER": systemd_dir / "mihomo-sub-generator-certbot-renew.timer",
        "NGINX_CONFIG_DIR": nginx_dir,
        "NGINX_MANAGED_CONFIGS": (
            nginx_dir / "mihomo-sub-generator-ip.conf",
            nginx_dir / "mihomo-sub-generator-domain.conf",
        ),
        "CERTBOT_VENV": install_dir / "certbot",
        "LE_CONFIG_DIR": config_dir / "letsencrypt",
        "LE_WORK_DIR": state_dir / "letsencrypt-work",
        "LE_LOGS_DIR": state_dir / "letsencrypt-logs",
        "WEBROOT": webroot,
        "DEPLOY_HOOK": hook,
    }

    for module in (removal_preflight, removal_ownership):
        for name, value in paths.items():
            if hasattr(module, name):
                monkeypatch.setattr(module, name, value)
    for name in (
        "APP_NAME", "NGINX", "NGINX_CONFIG_DIR", "RENEW_SERVICE",
        "RENEW_TIMER", "SYSTEMCTL", "USERDEL", "GROUPDEL", "INSTALL_DIR",
        "STATE_DIR", "CONFIG_DIR",
    ):
        if hasattr(removal_executor, name):
            value = paths.get(name, getattr(removal_executor, name))
            if name == "NGINX":
                value = str(tmp_path / "nginx-not-installed")
            monkeypatch.setattr(removal_executor, name, value)

    return paths


def _make_installation(paths):
    for directory in (
        paths["INSTALL_DIR"] / "app",
        paths["INSTALL_DIR"] / "templates",
        paths["INSTALL_DIR"] / ".venv",
        paths["CERTBOT_VENV"],
        paths["STATE_DIR"] / "generated",
        paths["LE_WORK_DIR"],
        paths["LE_LOGS_DIR"],
        paths["LE_CONFIG_DIR"],
        paths["WEBROOT"],
    ):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "payload").write_text("application data")

    for file_path in (
        paths["INSTALL_DIR"] / "requirements.txt",
        paths["STATE_DIR"] / "app.sqlite3",
        paths["ENV_FILE"],
        paths["UNIT_FILE"],
        paths["RENEW_SERVICE"],
        paths["RENEW_TIMER"],
        paths["DEPLOY_HOOK"],
    ):
        file_path.parent.mkdir(parents=True, exist_ok=True)
        if file_path == paths["UNIT_FILE"]:
            file_path.write_text(
                f"[Service]\nUser=mihomo-sub-generator\n"
                f"WorkingDirectory={paths['INSTALL_DIR']}\n"
            )
        else:
            file_path.write_text("managed")

    paths["STATE_FILE"].parent.mkdir(parents=True, exist_ok=True)
    save_state(paths["STATE_FILE"], _state())
    for nginx_file in paths["NGINX_MANAGED_CONFIGS"]:
        nginx_file.parent.mkdir(parents=True, exist_ok=True)
        nginx_file.write_text(f"{MANAGED_MARKER}\nserver {{}}\n")

    unrelated = paths["NGINX_CONFIG_DIR"] / "administrator.conf"
    unrelated.write_text("administrator-owned")
    return unrelated


def _inactive_systemd_runner(calls):
    def run(command, **kwargs):
        calls.append(command)
        if command[1:3] == ["is-active", "--quiet"]:
            return subprocess.CompletedProcess(command, 3, "", "")
        if command[1:3] == ["is-enabled", "--quiet"]:
            return subprocess.CompletedProcess(command, 1, "", "")
        return subprocess.CompletedProcess(command, 0, "", "")
    return run


def test_remove_path_unlinks_symlink_without_following_target(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "keep").write_text("preserve")
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)

    remove._remove_path(link)

    assert not link.is_symlink()
    assert (target / "keep").read_text() == "preserve"


def test_full_removal_refuses_to_run_without_valid_install_state(monkeypatch, tmp_path):
    paths = _patch_paths(monkeypatch, tmp_path)
    paths["CONFIG_DIR"].mkdir(parents=True)
    calls = []
    with pytest.raises(RuntimeError, match="Installer state"):
        remove.remove_installation(
            runner=lambda *args, **kwargs: calls.append(args) or pytest.fail("must not run")
        )
    assert calls == []


def test_full_removal_uses_shared_plan_and_preserves_unrelated_nginx(
    monkeypatch, tmp_path
):
    paths = _patch_paths(monkeypatch, tmp_path)
    unrelated = _make_installation(paths)

    # This fixture represents an installation whose dedicated account has
    # already been removed; account preflight and strict execution are idempotent.
    monkeypatch.setattr(
        removal_ownership.pwd, "getpwnam",
        lambda _name: (_ for _ in ()).throw(KeyError()),
    )
    monkeypatch.setattr(
        removal_ownership.grp, "getgrnam",
        lambda _name: (_ for _ in ()).throw(KeyError()),
    )
    monkeypatch.setattr(removal_ops.pwd, "getpwnam", removal_ownership.pwd.getpwnam)
    monkeypatch.setattr(removal_ops.grp, "getgrnam", removal_ownership.grp.getgrnam)

    calls = []
    warnings = remove.remove_installation(runner=_inactive_systemd_runner(calls))

    assert warnings == []
    assert not paths["INSTALL_DIR"].exists()
    assert not paths["STATE_DIR"].exists()
    assert not paths["CONFIG_DIR"].exists()
    assert not paths["WEBROOT"].exists()
    assert not paths["UNIT_FILE"].exists()
    assert not paths["RENEW_SERVICE"].exists()
    assert not paths["RENEW_TIMER"].exists()
    assert not paths["DEPLOY_HOOK"].exists()
    assert all(not path.exists() for path in paths["NGINX_MANAGED_CONFIGS"])
    assert unrelated.read_text() == "administrator-owned"

    assert [removal_executor.SYSTEMCTL, "disable", "--now", "mihomo-sub-generator.service"] in calls
    assert [removal_executor.SYSTEMCTL, "disable", "--now", "mihomo-sub-generator-certbot-renew.timer"] in calls
    assert [removal_executor.SYSTEMCTL, "stop", "mihomo-sub-generator-certbot-renew.service"] in calls
    assert [removal_executor.SYSTEMCTL, "daemon-reload"] in calls
    assert not any(
        "apt-get" in command[0] and any(arg in {"remove", "purge"} for arg in command)
        for command in calls
    )
