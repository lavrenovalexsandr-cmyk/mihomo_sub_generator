from __future__ import annotations

import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.installer import removal_ownership as ownership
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


def _configure(monkeypatch, tmp_path):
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
        "NGINX_MANAGED_CONFIGS": (nginx / "app-ip.conf", nginx / "app-domain.conf"),
    }
    for name, value in values.items():
        monkeypatch.setattr(preflight, name, value)
        if hasattr(ownership, name):
            monkeypatch.setattr(ownership, name, value)

    install.parent.mkdir(parents=True)
    state.mkdir(parents=True)
    config.mkdir(parents=True)
    save_state(values["STATE_FILE"], _state())
    return values


def _preflight(paths):
    plan = build_removal_plan(
        RemovalSelection(frozenset({
            RemovalComponent.SYSTEM_ACCOUNT,
            RemovalComponent.APPLICATION_DATA,
        }))
    )
    return preflight.resolve_removal_preflight(plan)


def _account_lookups(uid=4242, gid=4343):
    return (
        lambda _name: SimpleNamespace(pw_uid=uid, pw_gid=gid),
        lambda _name: SimpleNamespace(gr_gid=gid, gr_mem=()),
    )


def test_account_check_allows_shared_root_that_will_be_empty(monkeypatch, tmp_path):
    paths = _configure(monkeypatch, tmp_path)
    (paths["STATE_DIR"] / "app.sqlite3").write_text("db")
    (paths["STATE_DIR"] / "generated").mkdir()
    result = _preflight(paths)
    # Model the installer metadata having already been selected and removed.
    paths["STATE_FILE"].unlink()
    paths["CONFIG_DIR"].rmdir()
    user_lookup, group_lookup = _account_lookups()

    checked = ownership.check_account_ownership(
        result, user_lookup=user_lookup, group_lookup=group_lookup
    )

    assert checked.uid == 4242
    assert checked.gid == 4343
    assert paths["STATE_DIR"] in checked.empty_parent_directories


@pytest.mark.parametrize(
    ("owned_uid", "owned_gid"),
    [(4242, 0), (0, 4343)],
)
def test_account_check_rejects_retained_file_owned_by_app_uid_or_gid(
    monkeypatch, tmp_path, owned_uid, owned_gid
):
    paths = _configure(monkeypatch, tmp_path)
    retained = paths["CONFIG_DIR"] / "app.env"
    retained.write_text("secret")
    result = _preflight(paths)
    original_lstat = Path.lstat

    def fake_lstat(path):
        info = original_lstat(path)
        if path == retained:
            return SimpleNamespace(
                st_uid=owned_uid, st_gid=owned_gid, st_mode=stat.S_IFREG | 0o600
            )
        return info

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    user_lookup, group_lookup = _account_lookups()

    with pytest.raises(RuntimeError, match="retained resource is owned"):
        ownership.check_account_ownership(
            result, user_lookup=user_lookup, group_lookup=group_lookup
        )


def test_account_check_rejects_non_empty_shared_root(monkeypatch, tmp_path):
    paths = _configure(monkeypatch, tmp_path)
    result = _preflight(paths)
    user_lookup, group_lookup = _account_lookups()

    with pytest.raises(RuntimeError, match="will remain non-empty"):
        ownership.check_account_ownership(
            result, user_lookup=user_lookup, group_lookup=group_lookup
        )


def test_account_check_rejects_unknown_file_in_managed_root(monkeypatch, tmp_path):
    paths = _configure(monkeypatch, tmp_path)
    (paths["CONFIG_DIR"] / "unexpected.backup").write_text("unknown")
    result = _preflight(paths)
    user_lookup, group_lookup = _account_lookups()

    with pytest.raises(RuntimeError, match="unknown retained path"):
        ownership.check_account_ownership(
            result, user_lookup=user_lookup, group_lookup=group_lookup
        )


def test_account_check_does_not_follow_preserved_symlink(monkeypatch, tmp_path):
    paths = _configure(monkeypatch, tmp_path)
    outside = tmp_path / "outside"
    outside.write_text("outside")
    link = paths["CONFIG_DIR"] / "app.env"
    link.symlink_to(outside)
    info = ownership._check_node_ownership(link, 4242, 4343)

    assert stat.S_ISLNK(info.st_mode)
    assert link.is_symlink()



def test_temporary_runtime_service_is_still_retained_for_account_ownership_check(
    monkeypatch, tmp_path
):
    paths = _configure(monkeypatch, tmp_path)
    unit = paths["UNIT_FILE"]
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(
        f"[Service]\nUser={ownership.APP_NAME}\n"
        f"WorkingDirectory={paths['INSTALL_DIR']}\n"
    )
    result = _preflight(paths)

    assert result.runtime_service_path == unit
    assert all(unit not in selected for _resource, selected in result.paths)

    original_lstat = Path.lstat

    def fake_lstat(path):
        info = original_lstat(path)
        if path == unit:
            return SimpleNamespace(
                st_uid=4242,
                st_gid=0,
                st_mode=stat.S_IFREG | 0o644,
            )
        return info

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    user_lookup, group_lookup = _account_lookups()

    with pytest.raises(RuntimeError, match="retained resource is owned"):
        ownership.check_account_ownership(
            result, user_lookup=user_lookup, group_lookup=group_lookup
        )



def test_account_check_rejects_non_private_group(monkeypatch, tmp_path):
    paths = _configure(monkeypatch, tmp_path)
    result = _preflight(paths)
    user_lookup = lambda _name: SimpleNamespace(pw_uid=4242, pw_gid=9999)
    group_lookup = lambda _name: SimpleNamespace(gr_gid=4343, gr_mem=())

    with pytest.raises(RuntimeError, match="not the account's private primary group"):
        ownership.check_account_ownership(
            result, user_lookup=user_lookup, group_lookup=group_lookup
        )



def test_account_check_rejects_group_with_other_members(monkeypatch, tmp_path):
    paths = _configure(monkeypatch, tmp_path)
    result = _preflight(paths)
    user_lookup, _group_lookup = _account_lookups()
    group_lookup = lambda _name: SimpleNamespace(gr_gid=4343, gr_mem=["another-user"])

    with pytest.raises(RuntimeError, match="other supplementary members"):
        ownership.check_account_ownership(
            result, user_lookup=user_lookup, group_lookup=group_lookup
        )



def test_account_check_rejects_group_used_as_another_accounts_primary_group(
    monkeypatch, tmp_path
):
    paths = _configure(monkeypatch, tmp_path)
    result = _preflight(paths)
    user_lookup, group_lookup = _account_lookups()
    passwd_lookup = lambda: [
        SimpleNamespace(pw_name="mihomo-sub-generator", pw_gid=4343),
        SimpleNamespace(pw_name="other-service", pw_gid=4343),
    ]

    with pytest.raises(RuntimeError, match="primary group of other accounts"):
        ownership.check_account_ownership(
            result,
            user_lookup=user_lookup,
            group_lookup=group_lookup,
            passwd_lookup=passwd_lookup,
        )
