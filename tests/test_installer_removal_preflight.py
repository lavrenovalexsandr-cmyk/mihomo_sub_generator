from __future__ import annotations

from pathlib import Path

import pytest

from scripts.installer import removal_preflight as preflight
from scripts.installer.removal_plan import (
    RemovalComponent,
    RemovalSelection,
    build_removal_plan,
)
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


def _configure_paths(monkeypatch, tmp_path):
    install = tmp_path / "opt" / "app"
    state = tmp_path / "var" / "lib" / "app"
    config = tmp_path / "etc" / "app"
    nginx = tmp_path / "nginx" / "conf.d"
    systemd = tmp_path / "systemd"
    hook_dir = tmp_path / "usr" / "local" / "sbin"

    values = {
        "INSTALL_DIR": install,
        "STATE_DIR": state,
        "CONFIG_DIR": config,
        "STATE_FILE": config / "install.json",
        "ENV_FILE": config / "app.env",
        "CERTBOT_VENV": install / "certbot",
        "LE_CONFIG_DIR": config / "letsencrypt",
        "LE_WORK_DIR": state / "letsencrypt-work",
        "LE_LOGS_DIR": state / "letsencrypt-logs",
        "WEBROOT": tmp_path / "var" / "lib" / "app-acme",
        "DEPLOY_HOOK": hook_dir / "app-cert-deploy",
        "RENEW_SERVICE": systemd / "app-certbot-renew.service",
        "RENEW_TIMER": systemd / "app-certbot-renew.timer",
        "UNIT_FILE": systemd / "app.service",
        "NGINX_CONFIG_DIR": nginx,
        "NGINX_MANAGED_CONFIGS": (
            nginx / "app-ip.conf",
            nginx / "app-domain.conf",
        ),
    }
    for name, value in values.items():
        monkeypatch.setattr(preflight, name, value)

    install.parent.mkdir(parents=True)
    state.parent.mkdir(parents=True)
    config.mkdir(parents=True)
    save_state(values["STATE_FILE"], _state())
    return values


def _plan(*components):
    return build_removal_plan(RemovalSelection(frozenset(components)))


def test_preflight_resolves_only_selected_application_files_and_service(monkeypatch, tmp_path):
    paths = _configure_paths(monkeypatch, tmp_path)
    (paths["INSTALL_DIR"] / "app").mkdir(parents=True)
    (paths["INSTALL_DIR"] / "templates").mkdir()
    (paths["INSTALL_DIR"] / "requirements.txt").write_text("fastapi")
    (paths["INSTALL_DIR"] / ".venv").mkdir()
    (paths["INSTALL_DIR"] / "certbot").mkdir()
    paths["UNIT_FILE"].parent.mkdir(parents=True)
    paths["UNIT_FILE"].write_text(
        f"[Service]\nUser={preflight.APP_NAME}\n"
        f"WorkingDirectory={paths['INSTALL_DIR']}\n"
    )

    result = preflight.resolve_removal_preflight(
        _plan(RemovalComponent.APPLICATION_FILES)
    )

    assert result.paths_for("application_code") == (paths["INSTALL_DIR"] / "app",)
    assert result.paths_for("application_virtualenv") == (paths["INSTALL_DIR"] / ".venv",)
    assert result.paths_for("application_systemd_unit") == (paths["UNIT_FILE"],)
    assert paths["INSTALL_DIR"] / "certbot" not in result.paths_for("application_virtualenv")
    assert paths["INSTALL_DIR"].exists()


def test_preflight_does_not_reject_unselected_symlinked_resource_root(monkeypatch, tmp_path):
    paths = _configure_paths(monkeypatch, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    paths["INSTALL_DIR"].symlink_to(outside, target_is_directory=True)

    result = preflight.resolve_removal_preflight(
        _plan(RemovalComponent.APPLICATION_CONFIG)
    )

    assert result.paths_for("application_env") == (paths["ENV_FILE"],)


def test_preflight_rejects_selected_resource_root_symlink(monkeypatch, tmp_path):
    paths = _configure_paths(monkeypatch, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    paths["STATE_DIR"].symlink_to(outside, target_is_directory=True)

    with pytest.raises(RuntimeError, match="symlink"):
        preflight.resolve_removal_preflight(
            _plan(RemovalComponent.APPLICATION_DATA)
        )


def test_preflight_rejects_mount_point_before_any_mutation(monkeypatch, tmp_path):
    paths = _configure_paths(monkeypatch, tmp_path)
    paths["STATE_DIR"].mkdir(parents=True)
    monkeypatch.setattr(
        preflight.os.path, "ismount",
        lambda path: Path(path) == paths["STATE_DIR"],
    )

    with pytest.raises(RuntimeError, match="mount point"):
        preflight.resolve_removal_preflight(
            _plan(RemovalComponent.APPLICATION_DATA)
        )

    assert paths["STATE_DIR"].is_dir()


def test_preflight_checks_managed_nginx_marker(monkeypatch, tmp_path):
    paths = _configure_paths(monkeypatch, tmp_path)
    nginx_file = paths["NGINX_MANAGED_CONFIGS"][0]
    nginx_file.parent.mkdir(parents=True)
    nginx_file.write_text("server {}")

    with pytest.raises(RuntimeError, match="without the application marker"):
        preflight.resolve_removal_preflight(
            _plan(RemovalComponent.NGINX_CONFIG)
        )


def test_preflight_accepts_missing_selected_files_for_safe_retry(monkeypatch, tmp_path):
    _configure_paths(monkeypatch, tmp_path)

    result = preflight.resolve_removal_preflight(
        _plan(RemovalComponent.APPLICATION_DATA)
    )

    assert result.paths_for("sqlite_database")
    assert result.paths_for("generated_files")



def test_preflight_validates_service_for_data_removal_without_removing_unit(
    monkeypatch, tmp_path
):
    paths = _configure_paths(monkeypatch, tmp_path)
    paths["UNIT_FILE"].parent.mkdir(parents=True, exist_ok=True)
    paths["UNIT_FILE"].write_text(
        f"[Service]\nUser={preflight.APP_NAME}\n"
        f"WorkingDirectory={paths['INSTALL_DIR']}\n"
    )

    result = preflight.resolve_removal_preflight(
        _plan(RemovalComponent.APPLICATION_DATA)
    )

    assert result.paths_for("application_service_runtime") == (paths["UNIT_FILE"],)
    assert result.paths_for("application_systemd_unit") == ()
    assert paths["UNIT_FILE"].exists()
