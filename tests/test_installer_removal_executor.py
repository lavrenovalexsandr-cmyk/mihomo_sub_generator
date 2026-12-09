from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.installer import removal_executor
from scripts.installer.removal_plan import (
    RemovalComponent,
    RemovalSelection,
    build_removal_plan,
)
from scripts.installer.removal_validation import ValidatedRemoval


def _validated(tmp_path, *components):
    plan = build_removal_plan(RemovalSelection(frozenset(components)))
    paths = {}

    def add(resource, path, *, directory=False, content="data"):
        path.parent.mkdir(parents=True, exist_ok=True)
        if directory:
            path.mkdir(exist_ok=True)
            (path / "payload").write_text(content)
        else:
            path.write_text(content)
        paths[resource] = (path,)

    install = tmp_path / "opt" / "mihomo-sub-generator"
    state = tmp_path / "var" / "lib" / "mihomo-sub-generator"
    config = tmp_path / "etc" / "mihomo-sub-generator"
    systemd = tmp_path / "systemd"

    for action in plan.actions:
        resource = action.resource
        if resource == "application_systemd_unit":
            add(resource, systemd / "mihomo-sub-generator.service",
                content=f"[Service]\nUser=mihomo-sub-generator\nWorkingDirectory={install}\n")
        elif resource == "application_code":
            add(resource, install / "app", directory=True)
        elif resource == "application_templates":
            add(resource, install / "templates", directory=True)
        elif resource == "application_requirements":
            add(resource, install / "requirements.txt")
        elif resource == "application_virtualenv":
            add(resource, install / ".venv", directory=True)
        elif resource == "sqlite_database":
            add(resource, state / "app.sqlite3")
        elif resource == "generated_files":
            add(resource, state / "generated", directory=True)
        elif resource == "application_env":
            add(resource, config / "app.env")

    if any(
        action.resource in {"sqlite_database", "generated_files", "application_env"}
        for action in plan.actions
    ) and "application_systemd_unit" not in {
        action.resource for action in plan.actions
    }:
        runtime_service_path = systemd / "mihomo-sub-generator.service"
    else:
        runtime_service_path = None

    preflight = SimpleNamespace(
        paths_for=lambda resource: paths.get(resource, ()),
        runtime_service_path=runtime_service_path,
    )
    return ValidatedRemoval(plan=plan, preflight=preflight), paths


def _runner(calls, *, disable_status=0, reload_status=0):
    def run(command, **kwargs):
        calls.append(command)
        if command[1:3] == ["is-active", "--quiet"]:
            return subprocess.CompletedProcess(command, 3, "", "")
        if command[1:3] == ["is-enabled", "--quiet"]:
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[1:3] == ["disable", "--now"]:
            return subprocess.CompletedProcess(command, disable_status, "", "disable failed")
        if command[1:2] == ["daemon-reload"]:
            return subprocess.CompletedProcess(command, reload_status, "", "reload failed")
        return subprocess.CompletedProcess(command, 0, "", "")
    return run


def test_application_files_remove_only_selected_paths_and_service(monkeypatch, tmp_path):
    validated, paths = _validated(tmp_path, RemovalComponent.APPLICATION_FILES)
    install = tmp_path / "opt" / "mihomo-sub-generator"
    certbot = install / "certbot"
    certbot.mkdir(parents=True)
    (certbot / "keep").write_text("certbot")
    state_db = tmp_path / "var" / "lib" / "mihomo-sub-generator" / "app.sqlite3"
    state_db.parent.mkdir(parents=True, exist_ok=True)
    state_db.write_text("database")
    env = tmp_path / "etc" / "mihomo-sub-generator" / "app.env"
    env.parent.mkdir(parents=True, exist_ok=True)
    env.write_text("SECRET=value")

    calls = []
    monkeypatch.setattr(removal_executor, "SYSTEMCTL", "/test/systemctl")
    report = removal_executor.execute_application_removal(
        validated, runner=_runner(calls)
    )

    assert report.completed
    assert set(report.removed_resources) == {
        "application_systemd_unit", "application_code",
        "application_templates", "application_requirements",
        "application_virtualenv",
    }
    assert not paths["application_systemd_unit"][0].exists()
    assert not paths["application_code"][0].exists()
    assert not paths["application_templates"][0].exists()
    assert not paths["application_requirements"][0].exists()
    assert not paths["application_virtualenv"][0].exists()
    assert (certbot / "keep").read_text() == "certbot"
    assert state_db.read_text() == "database"
    assert env.read_text() == "SECRET=value"
    assert ["/test/systemctl", "disable", "--now", "mihomo-sub-generator.service"] in calls
    assert ["/test/systemctl", "daemon-reload"] in calls


def test_data_and_config_are_deleted_only_when_explicitly_selected(tmp_path):
    validated, paths = _validated(
        tmp_path, RemovalComponent.APPLICATION_DATA, RemovalComponent.APPLICATION_CONFIG
    )
    calls = []
    report = removal_executor.execute_application_removal(
        validated, runner=_runner(calls)
    )

    assert report.completed
    assert set(report.removed_resources) == {
        "application_systemd_unit", "sqlite_database",
        "generated_files", "application_env",
    }
    assert all(not path.exists() for values in paths.values() for path in values)
    assert (tmp_path / "var" / "lib" / "mihomo-sub-generator").is_dir()
    assert (tmp_path / "etc" / "mihomo-sub-generator").is_dir()


def test_executor_stops_before_file_deletion_when_service_cannot_be_disabled(monkeypatch, tmp_path):
    validated, paths = _validated(tmp_path, RemovalComponent.APPLICATION_FILES)
    monkeypatch.setattr(removal_executor, "SYSTEMCTL", "/test/systemctl")
    calls = []
    report = removal_executor.execute_application_removal(
        validated, runner=_runner(calls, disable_status=1)
    )

    assert not report.completed
    assert report.removed_resources == ()
    assert "application_systemd_unit" in report.errors[0]
    assert paths["application_systemd_unit"][0].exists()
    assert paths["application_code"][0].exists()
    assert not any(command[-1:] == ["daemon-reload"] for command in calls)


def test_nested_mount_point_blocks_directory_deletion_before_contents_change(
    monkeypatch, tmp_path
):
    validated, paths = _validated(tmp_path, RemovalComponent.APPLICATION_FILES)
    app_dir = paths["application_code"][0]
    nested_mount = app_dir / "mounted"
    nested_mount.mkdir()
    (nested_mount / "keep").write_text("mounted data")

    from scripts.installer import removal_ops
    real_ismount = removal_ops.os.path.ismount
    monkeypatch.setattr(
        removal_ops.os.path, "ismount",
        lambda path: Path(path) == nested_mount or real_ismount(path),
    )
    monkeypatch.setattr(removal_executor, "SYSTEMCTL", "/test/systemctl")
    calls = []
    report = removal_executor.execute_application_removal(
        validated, runner=_runner(calls)
    )

    assert not report.completed
    assert "mount point" in report.errors[0]
    assert nested_mount.is_dir()
    assert (nested_mount / "keep").read_text() == "mounted data"
    assert paths["application_systemd_unit"][0].exists()
    assert calls == []


def test_unsupported_infrastructure_plan_is_rejected_before_any_mutation(tmp_path):
    validated, paths = _validated(
        tmp_path, RemovalComponent.APPLICATION_DATA, RemovalComponent.NGINX_CONFIG
    )
    report = removal_executor.execute_application_removal(
        validated, runner=lambda *args, **kwargs: pytest.fail("must not run")
    )

    assert not report.completed
    assert "managed_nginx_config" in report.errors[0]
    assert all(
        path.exists()
        for values in paths.values()
        for path in values
    )


def test_missing_selected_resources_are_idempotently_accepted(tmp_path):
    validated, paths = _validated(tmp_path, RemovalComponent.APPLICATION_CONFIG)
    env = paths["application_env"][0]
    env.unlink()

    def inactive_runner(command, **kwargs):
        if command[1:3] == ["is-active", "--quiet"]:
            return subprocess.CompletedProcess(command, 3, "", "")
        return subprocess.CompletedProcess(command, 0, "", "")

    report = removal_executor.execute_application_removal(
        validated, runner=inactive_runner
    )

    assert report.completed
    assert report.removed_resources == (
        "application_systemd_unit", "application_env"
    )



def test_executor_rejects_resource_replaced_by_symlink_after_preflight(tmp_path):
    validated, paths = _validated(tmp_path, RemovalComponent.APPLICATION_CONFIG)
    env = paths["application_env"][0]
    outside = tmp_path / "outside-secret"
    outside.write_text("must remain")
    env.unlink()
    env.symlink_to(outside)

    report = removal_executor.execute_application_removal(
        validated, runner=lambda *args, **kwargs: pytest.fail("no service selected")
    )

    assert not report.completed
    assert "symlink" in report.errors[0]
    assert env.is_symlink()
    assert outside.read_text() == "must remain"



def test_preflight_mapping_error_prevents_all_mutations(tmp_path):
    validated, paths = _validated(tmp_path, RemovalComponent.APPLICATION_FILES)
    original_paths_for = validated.preflight.paths_for
    validated.preflight.paths_for = lambda resource: (
        () if resource == "application_templates" else original_paths_for(resource)
    )

    report = removal_executor.execute_application_removal(
        validated, runner=lambda *args, **kwargs: pytest.fail("must not run")
    )

    assert not report.completed
    assert "application_templates" in report.errors[0]
    assert all(
        path.exists()
        for values in paths.values()
        for path in values
    )


def test_systemd_reload_failure_is_reported_as_warning(monkeypatch, tmp_path):
    validated, paths = _validated(tmp_path, RemovalComponent.APPLICATION_SERVICE)
    monkeypatch.setattr(removal_executor, "SYSTEMCTL", "/test/systemctl")
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if command[1:3] == ["is-active", "--quiet"]:
            return subprocess.CompletedProcess(command, 3, "", "")
        if command[1:3] == ["is-enabled", "--quiet"]:
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[1:2] == ["daemon-reload"]:
            return subprocess.CompletedProcess(command, 1, "", "reload failed")
        return subprocess.CompletedProcess(command, 0, "", "")

    report = removal_executor.execute_application_removal(validated, runner=runner)

    assert report.completed
    assert not paths["application_systemd_unit"][0].exists()
    assert report.warnings == (
        "Could not reload systemd unit definitions: reload failed",
    )



def test_data_removal_temporarily_stops_and_restarts_active_service(monkeypatch, tmp_path):
    validated, paths = _validated(tmp_path, RemovalComponent.APPLICATION_DATA)
    monkeypatch.setattr(removal_executor, "SYSTEMCTL", "/test/systemctl")
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if command[1:3] == ["is-active", "--quiet"]:
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(command, 0, "", "")

    report = removal_executor.execute_application_removal(validated, runner=runner)

    assert report.completed
    assert report.removed_resources == ("sqlite_database", "generated_files")
    assert ["/test/systemctl", "stop", "mihomo-sub-generator.service"] in calls
    assert ["/test/systemctl", "start", "mihomo-sub-generator.service"] in calls
    assert calls.index(["/test/systemctl", "stop", "mihomo-sub-generator.service"]) < calls.index(
        ["/test/systemctl", "start", "mihomo-sub-generator.service"]
    )


def test_config_removal_also_removes_service_unit(monkeypatch, tmp_path):
    validated, paths = _validated(tmp_path, RemovalComponent.APPLICATION_CONFIG)
    monkeypatch.setattr(removal_executor, "SYSTEMCTL", "/test/systemctl")
    calls = []

    report = removal_executor.execute_application_removal(
        validated, runner=_runner(calls)
    )

    assert report.completed
    assert not paths["application_env"][0].exists()
    assert not paths["application_systemd_unit"][0].exists()
    assert set(report.removed_resources) == {
        "application_systemd_unit", "application_env"
    }
    assert not report.warnings
    assert ["/test/systemctl", "disable", "--now", "mihomo-sub-generator.service"] in calls
    assert ["/test/systemctl", "daemon-reload"] in calls


def test_service_stop_failure_prevents_data_deletion(monkeypatch, tmp_path):
    validated, paths = _validated(tmp_path, RemovalComponent.APPLICATION_DATA)
    monkeypatch.setattr(removal_executor, "SYSTEMCTL", "/test/systemctl")

    def runner(command, **kwargs):
        if command[1:3] == ["is-active", "--quiet"]:
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[1:2] == ["stop"]:
            return subprocess.CompletedProcess(command, 1, "", "stop denied")
        return subprocess.CompletedProcess(command, 0, "", "")

    report = removal_executor.execute_application_removal(validated, runner=runner)

    assert not report.completed
    assert "application_service_stop" in report.errors[0]
    assert all(
        path.exists()
        for values in paths.values()
        for path in values
    )



def test_account_and_metadata_are_removed_in_order_and_empty_roots_cleaned(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace
    from scripts.installer import removal_ops

    config = tmp_path / "etc" / "app"
    install = tmp_path / "opt" / "app"
    state = tmp_path / "var" / "lib" / "app"
    for directory in (config, install, state):
        directory.mkdir(parents=True)
    metadata = config / "install.json"
    metadata.write_text("{}")

    plan = SimpleNamespace(
        actions=(
            SimpleNamespace(resource="application_system_account"),
            SimpleNamespace(resource="installer_state_metadata"),
        ),
        preserved=frozenset(),
    )
    preflight = SimpleNamespace(
        paths_for=lambda resource: (metadata,) if resource == "installer_state_metadata" else (),
        runtime_service_path=None,
    )
    validated = ValidatedRemoval(
        plan=plan,
        preflight=preflight,
        account_ownership=SimpleNamespace(
            uid=4242, gid=4343,
            empty_parent_directories=(config, install, state),
        ),
    )
    monkeypatch.setattr(removal_executor, "USERDEL", "/test/userdel")
    monkeypatch.setattr(removal_executor, "GROUPDEL", "/test/groupdel")
    monkeypatch.setattr(removal_executor, "INSTALL_DIR", install)
    monkeypatch.setattr(removal_executor, "STATE_DIR", state)
    monkeypatch.setattr(removal_executor, "CONFIG_DIR", config)
    monkeypatch.setattr(removal_ops.pwd, "getpwnam", lambda _name: object())
    monkeypatch.setattr(
        removal_ops.grp, "getgrnam",
        lambda _name: (_ for _ in ()).throw(KeyError()),
    )
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if command == ["/test/userdel", "mihomo-sub-generator"]:
            assert metadata.exists(), "installer metadata must survive until account removal"
        return subprocess.CompletedProcess(command, 0, "", "")

    report = removal_executor.execute_application_removal(validated, runner=runner)

    assert report.completed
    assert report.removed_resources == (
        "application_system_account", "installer_state_metadata"
    )
    assert calls == [["/test/userdel", "mihomo-sub-generator"]]
    assert not metadata.exists()
    assert not config.exists()
    assert not install.exists()
    assert not state.exists()


def test_account_removal_failure_preserves_final_installer_metadata(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace
    from scripts.installer import removal_ops

    config = tmp_path / "etc" / "app"
    config.mkdir(parents=True)
    metadata = config / "install.json"
    metadata.write_text("{}")
    plan = SimpleNamespace(
        actions=(
            SimpleNamespace(resource="application_system_account"),
            SimpleNamespace(resource="installer_state_metadata"),
        ),
        preserved=frozenset(),
    )
    validated = ValidatedRemoval(
        plan=plan,
        preflight=SimpleNamespace(
            paths_for=lambda resource: (metadata,) if resource == "installer_state_metadata" else (),
            runtime_service_path=None,
        ),
        account_ownership=SimpleNamespace(uid=4242, gid=4343, empty_parent_directories=(config,)),
    )
    monkeypatch.setattr(removal_executor, "USERDEL", "/test/userdel")
    monkeypatch.setattr(removal_executor, "GROUPDEL", "/test/groupdel")
    monkeypatch.setattr(removal_executor, "INSTALL_DIR", tmp_path / "opt" / "app")
    monkeypatch.setattr(removal_executor, "STATE_DIR", tmp_path / "var" / "lib" / "app")
    monkeypatch.setattr(removal_executor, "CONFIG_DIR", config)
    monkeypatch.setattr(removal_ops.pwd, "getpwnam", lambda _name: object())
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 1, "", "account is in use")

    report = removal_executor.execute_application_removal(validated, runner=runner)

    assert not report.completed
    assert "application_system_account" in report.errors[0]
    assert metadata.read_text() == "{}"
    assert calls == [["/test/userdel", "mihomo-sub-generator"]]
