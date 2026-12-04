from __future__ import annotations

import subprocess

import pytest

from scripts.installer import core, nginx_domain, nginx_ip


@pytest.mark.parametrize("module", [core, nginx_domain, nginx_ip])
def test_apt_commands_wait_for_dpkg_frontend_lock(monkeypatch, module):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    module._run([module.APT_GET, "install", "-y", "nginx"], timeout=900)

    command, kwargs = calls[0]
    assert command == [
        module.APT_GET,
        "-o",
        "DPkg::Lock::Timeout=600",
        "install",
        "-y",
        "nginx",
    ]
    assert kwargs["timeout"] == 900


@pytest.mark.parametrize("module", [core, nginx_domain, nginx_ip])
def test_non_apt_commands_are_not_modified(monkeypatch, module):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    command = ["/usr/bin/systemctl", "daemon-reload"]
    module._run(command)

    assert calls[0][0] == command
