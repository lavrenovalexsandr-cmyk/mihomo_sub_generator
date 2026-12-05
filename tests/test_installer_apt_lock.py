from __future__ import annotations

import subprocess

import pytest

from scripts.installer import commands, core, nginx_domain, nginx_ip


@pytest.mark.parametrize("operation", [
    ["update"],
    ["install", "-y", "python3-venv"],
    ["install", "-y", "nginx"],
])
def test_every_apt_operation_waits_for_dpkg_lock(monkeypatch, operation):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(commands.subprocess, "run", fake_run)

    result = commands.run_command(
        ["/usr/bin/apt-get", *operation],
        timeout=900,
        capture_output=True,
    )

    command, kwargs = calls[0]
    assert command == [
        "/usr/bin/apt-get",
        "-o",
        "DPkg::Lock::Timeout=600",
        *operation,
    ]
    assert kwargs == {
        "check": True,
        "text": True,
        "capture_output": False,
        "timeout": 900,
    }
    assert result.returncode == 0


def test_non_apt_commands_are_not_modified(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(commands.subprocess, "run", fake_run)
    command = ["/usr/bin/systemctl", "daemon-reload"]

    commands.run_command(command)

    assert calls[0][0] == command


@pytest.mark.parametrize("module", [core, nginx_domain, nginx_ip])
def test_all_installer_stages_use_shared_command_runner(monkeypatch, module):
    calls = []

    def fake_run_command(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(module, "run_command", fake_run_command)

    module._run(["/usr/bin/apt-get", "update"])

    assert len(calls) == 1
    assert calls[0][0] == ["/usr/bin/apt-get", "update"]
    assert "timeout" in calls[0][1]
    assert calls[0][1].get("capture_output", False) is (module is not core)
