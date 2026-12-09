from __future__ import annotations

import subprocess

import pytest

from scripts.installer import removal_ops


def _result(command, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(
        command, returncode, stdout=stdout, stderr=stderr
    )


def test_remove_path_removes_regular_file_and_directory(tmp_path):
    file_path = tmp_path / "owned.txt"
    file_path.write_text("owned")
    directory = tmp_path / "owned-dir"
    directory.mkdir()
    (directory / "nested.txt").write_text("owned")

    removal_ops.remove_path(file_path)
    removal_ops.remove_path(directory)

    assert not file_path.exists()
    assert not directory.exists()


def test_remove_path_refuses_mount_point(monkeypatch, tmp_path):
    directory = tmp_path / "mount"
    directory.mkdir()
    monkeypatch.setattr(removal_ops.os.path, "ismount", lambda path: path == directory)

    with pytest.raises(RuntimeError, match="mount point"):
        removal_ops.remove_path(directory)

    assert directory.is_dir()


def test_stop_and_disable_units_preserves_expected_systemctl_order(tmp_path):
    unit_file = tmp_path / "app.service"
    unit_file.write_text("managed")
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if command[1:3] == ["is-active", "--quiet"]:
            return _result(command, 3)
        if command[1:3] == ["is-enabled", "--quiet"]:
            return _result(command, 0)
        return _result(command, 0)

    removal_ops.stop_and_disable_units(
        [("app.service", unit_file, True), ("renew.service", tmp_path / "renew.service", False)],
        runner=runner,
        systemctl="/usr/bin/systemctl",
    )

    assert calls == [
        ["/usr/bin/systemctl", "is-active", "--quiet", "app.service"],
        ["/usr/bin/systemctl", "is-enabled", "--quiet", "app.service"],
        ["/usr/bin/systemctl", "disable", "--now", "app.service"],
        ["/usr/bin/systemctl", "is-active", "--quiet", "renew.service"],
    ]


def test_stop_and_disable_units_aborts_when_disable_fails(tmp_path):
    unit_file = tmp_path / "app.service"
    unit_file.write_text("managed")

    def runner(command, **kwargs):
        if command[1:3] == ["is-active", "--quiet"]:
            return _result(command, 3)
        if command[1:3] == ["is-enabled", "--quiet"]:
            return _result(command, 0)
        return _result(command, 1, stderr="permission denied")

    with pytest.raises(RuntimeError, match="permission denied"):
        removal_ops.stop_and_disable_units(
            [("app.service", unit_file, True)],
            runner=runner,
            systemctl="/usr/bin/systemctl",
        )


def test_reload_systemd_returns_warning_only_on_failure():
    assert removal_ops.reload_systemd(
        runner=lambda command, **kwargs: _result(command),
        systemctl="/usr/bin/systemctl",
    ) is None

    warning = removal_ops.reload_systemd(
        runner=lambda command, **kwargs: _result(
            command, 1, stderr="daemon-reload failed\npermission denied"
        ),
        systemctl="/usr/bin/systemctl",
    )
    assert warning == "Could not reload systemd unit definitions: permission denied"


def test_remove_system_account_reports_user_and_group_failures(monkeypatch):
    monkeypatch.setattr(removal_ops.pwd, "getpwnam", lambda _name: object())
    monkeypatch.setattr(removal_ops.grp, "getgrnam", lambda _name: object())
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        return _result(command, 1, stderr="account is in use")

    warnings = removal_ops.remove_system_account(
        "app",
        userdel="/usr/sbin/userdel",
        groupdel="/usr/sbin/groupdel",
        runner=runner,
    )

    assert calls == [
        ["/usr/sbin/userdel", "app"],
        ["/usr/sbin/groupdel", "app"],
    ]
    assert len(warnings) == 2
    assert "system account: account is in use" in warnings[0]
    assert "system group: account is in use" in warnings[1]


def test_remove_system_account_ignores_missing_user_and_group(monkeypatch):
    def missing(_name):
        raise KeyError(_name)

    monkeypatch.setattr(removal_ops.pwd, "getpwnam", missing)
    monkeypatch.setattr(removal_ops.grp, "getgrnam", missing)

    warnings = removal_ops.remove_system_account(
        "app",
        userdel="/usr/sbin/userdel",
        groupdel="/usr/sbin/groupdel",
        runner=lambda *args, **kwargs: pytest.fail("must not run commands"),
    )

    assert warnings == []



def test_remove_path_refuses_nested_mount_before_removing_anything(monkeypatch, tmp_path):
    directory = tmp_path / "tree"
    nested = directory / "nested-mount"
    nested.mkdir(parents=True)
    (directory / "ordinary.txt").write_text("keep")
    (nested / "mounted.txt").write_text("mounted")

    real_ismount = removal_ops.os.path.ismount
    monkeypatch.setattr(
        removal_ops.os.path, "ismount",
        lambda path: path == nested or real_ismount(path),
    )

    with pytest.raises(RuntimeError, match="mount point"):
        removal_ops.remove_path(directory)

    assert (directory / "ordinary.txt").read_text() == "keep"
    assert (nested / "mounted.txt").read_text() == "mounted"


def test_stop_and_disable_units_fails_closed_on_unexpected_status_query(tmp_path):
    unit_file = tmp_path / "app.service"
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if command[1:3] == ["is-active", "--quiet"]:
            return _result(command, 1, stderr="system bus unavailable")
        return _result(command, 0)

    with pytest.raises(RuntimeError, match="Cannot determine whether"):
        removal_ops.stop_and_disable_units(
            [("app.service", unit_file, True)],
            runner=runner,
            systemctl="/usr/bin/systemctl",
        )

    assert len(calls) == 1
    assert calls[0][1:3] == ["is-active", "--quiet"]



def test_strict_account_removal_stops_after_userdel_failure(monkeypatch):
    monkeypatch.setattr(removal_ops.pwd, "getpwnam", lambda _name: object())
    monkeypatch.setattr(removal_ops.grp, "getgrnam", lambda _name: object())
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        return _result(command, 1, stderr="account is in use")

    with pytest.raises(RuntimeError, match="system account: account is in use"):
        removal_ops.remove_system_account_strict(
            "app", userdel="/usr/sbin/userdel",
            groupdel="/usr/sbin/groupdel", runner=runner,
        )

    assert calls == [["/usr/sbin/userdel", "app"]]


def test_strict_account_removal_skips_group_already_removed_by_userdel(monkeypatch):
    monkeypatch.setattr(removal_ops.pwd, "getpwnam", lambda _name: object())
    monkeypatch.setattr(
        removal_ops.grp, "getgrnam",
        lambda _name: (_ for _ in ()).throw(KeyError()),
    )
    calls = []

    removal_ops.remove_system_account_strict(
        "app", userdel="/usr/sbin/userdel",
        groupdel="/usr/sbin/groupdel",
        runner=lambda command, **kwargs: calls.append(command) or _result(command),
    )

    assert calls == [["/usr/sbin/userdel", "app"]]


def test_strict_account_removal_removes_remaining_private_group(monkeypatch):
    monkeypatch.setattr(
        removal_ops.pwd, "getpwnam",
        lambda _name: (_ for _ in ()).throw(KeyError()),
    )
    monkeypatch.setattr(removal_ops.grp, "getgrnam", lambda _name: object())
    calls = []

    removal_ops.remove_system_account_strict(
        "app", userdel="/usr/sbin/userdel",
        groupdel="/usr/sbin/groupdel",
        runner=lambda command, **kwargs: calls.append(command) or _result(command),
    )

    assert calls == [["/usr/sbin/groupdel", "app"]]
