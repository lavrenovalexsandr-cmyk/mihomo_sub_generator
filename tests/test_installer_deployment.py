from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from scripts.installer import deployment


def test_create_service_directories_registers_each_created_path(tmp_path, monkeypatch):
    monkeypatch.setattr(deployment.os, "chown", lambda *args: None)
    monkeypatch.setattr(deployment.os, "chmod", lambda *args: None)
    install_dir = tmp_path / "install"
    state_dir = tmp_path / "state"
    config_dir = tmp_path / "config"
    created = []

    deployment.create_service_directories(
        install_dir, state_dir, config_dir, 123, 456, created,
    )

    assert created == [
        install_dir, state_dir, state_dir / "generated", config_dir,
    ]
    assert all(path.is_dir() for path in created)


def test_create_service_directories_records_partial_progress(tmp_path, monkeypatch):
    monkeypatch.setattr(deployment.os, "chown", lambda *args: None)
    monkeypatch.setattr(deployment.os, "chmod", lambda *args: None)
    install_dir = tmp_path / "install"
    state_dir = tmp_path / "state"
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    created = []

    with pytest.raises(FileExistsError):
        deployment.create_service_directories(
            install_dir, state_dir, config_dir, 123, 456, created,
        )

    assert created == [install_dir, state_dir, state_dir / "generated"]
    assert all(path.is_dir() for path in created)


def test_copy_application_copies_only_application_files_and_sets_permissions(tmp_path, monkeypatch):
    source = tmp_path / "source"
    (source / "app" / "nested").mkdir(parents=True)
    (source / "templates").mkdir()
    (source / "app" / "main.py").write_text("application")
    (source / "app" / "nested" / "module.py").write_text("module")
    (source / "app" / ".env").write_text("secret")
    (source / "templates" / "by_Lavrenov.yaml").write_text("template")
    (source / "requirements.txt").write_text("fastapi")
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    ownership = []
    modes = []
    monkeypatch.setattr(deployment.os, "chown", lambda path, uid, gid: ownership.append((Path(path), uid, gid)))
    monkeypatch.setattr(deployment.os, "chmod", lambda path, mode, **kwargs: modes.append((Path(path), mode)))

    deployment.copy_application(source, install_dir)

    assert (install_dir / "app" / "main.py").read_text() == "application"
    assert (install_dir / "app" / "nested" / "module.py").read_text() == "module"
    assert not (install_dir / "app" / ".env").exists()
    assert (install_dir / "templates" / "by_Lavrenov.yaml").read_text() == "template"
    assert (install_dir / "requirements.txt").read_text() == "fastapi"
    assert (install_dir / "app").is_dir()
    assert (install_dir / "templates").is_dir()
    assert (install_dir / "app") in [path for path, _uid, _gid in ownership]
    assert (install_dir / "templates") in [path for path, _uid, _gid in ownership]
    assert (install_dir / "app", 0o755) in modes
    assert (install_dir / "templates", 0o755) in modes


def test_create_virtual_environment_uses_expected_options_and_restores_umask(tmp_path):
    original_umask = os.umask(0o077)
    observed = {}
    class FakeEnvBuilder:
        def __init__(self, **kwargs):
            observed["options"] = kwargs

        def create(self, path):
            observed["venv_umask"] = os.umask(0)
            os.umask(observed["venv_umask"])
            observed["path"] = path

    calls = []
    def runner(command, **kwargs):
        calls.append((command, kwargs))
        current = os.umask(0)
        os.umask(current)
        observed["pip_umask"] = current
        return subprocess.CompletedProcess(command, 0)

    try:
        deployment.create_virtual_environment(
            tmp_path, runner, env_builder=FakeEnvBuilder,
        )
        assert observed["options"] == {"with_pip": True, "clear": False, "symlinks": True}
        assert observed["path"] == tmp_path / ".venv"
        assert observed["venv_umask"] == 0o022
        assert observed["pip_umask"] == 0o022
        assert calls == [(
            [str(tmp_path / ".venv" / "bin" / "pip"), "install",
             "--disable-pip-version-check", "-r", str(tmp_path / "requirements.txt")],
            {"timeout": 900},
        )]
        assert os.umask(0) == 0o077
    finally:
        os.umask(original_umask)


def test_create_virtual_environment_restores_umask_after_failure(tmp_path):
    original_umask = os.umask(0o077)
    class FakeEnvBuilder:
        def __init__(self, **kwargs):
            pass

        def create(self, path):
            pass

    def fail_runner(*args, **kwargs):
        raise RuntimeError("pip failed")

    try:
        with pytest.raises(RuntimeError, match="pip failed"):
            deployment.create_virtual_environment(
                tmp_path, fail_runner, env_builder=FakeEnvBuilder,
            )
        current = os.umask(0)
        os.umask(current)
        assert current == 0o077
    finally:
        os.umask(original_umask)


def test_write_new_file_is_exclusive_and_applies_mode_and_owner(tmp_path, monkeypatch):
    path = tmp_path / "service.env"
    calls = []
    monkeypatch.setattr(deployment.os, "chown", lambda path, uid, gid: calls.append(("chown", uid, gid)))
    monkeypatch.setattr(deployment.os, "chmod", lambda path, mode: calls.append(("chmod", mode)))

    deployment.write_new_file(path, "KEY=value\n", 0o640, 0, 456)

    assert path.read_text() == "KEY=value\n"
    assert calls == [("chown", 0, 456), ("chmod", 0o640)]
    with pytest.raises(FileExistsError):
        deployment.write_new_file(path, "replace", 0o600, 0, 0)
    assert path.read_text() == "KEY=value\n"


def test_start_service_preserves_systemd_command_order_and_timeouts():
    calls = []
    logs = []
    def runner(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0)

    deployment.start_service("/usr/bin/systemctl", "example", runner, logs.append)

    assert calls == [
        (["/usr/bin/systemctl", "daemon-reload"], {}),
        (["/usr/bin/systemctl", "enable", "--now", "example.service"], {"timeout": 60}),
        (["/usr/bin/systemctl", "is-active", "--quiet", "example.service"], {"timeout": 15}),
    ]
    assert logs == [
        "  Reload systemd manager configuration",
        "  Enable and start application service",
        "  Confirm systemd reports the service as active",
    ]


def test_wait_for_health_retries_then_succeeds():
    logs = []
    calls = []
    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def urlopen(url, timeout):
        calls.append((url, timeout))
        if len(calls) == 1:
            raise OSError("not ready")
        return Response()

    pauses = []
    deployment.wait_for_health(
        38127, logs.append, urlopen=urlopen, sleep=pauses.append,
    )

    assert calls == [
        ("http://127.0.0.1:38127/health", 3),
        ("http://127.0.0.1:38127/health", 3),
    ]
    assert pauses == [1]
    assert logs[0] == "Stage 10/10: wait for local health endpoint (port 38127)"
    assert "Health check passed on attempt 2/10" in logs[-1]


def test_wait_for_health_fails_after_ten_connection_errors():
    calls = []
    def urlopen(url, timeout):
        calls.append((url, timeout))
        raise OSError("connection refused")

    with pytest.raises(RuntimeError, match="did not respond after 10 attempts"):
        deployment.wait_for_health(
            38127, lambda _message: None, urlopen=urlopen, sleep=lambda _seconds: None,
        )
    assert len(calls) == 10
