from __future__ import annotations

import subprocess

import pytest

from scripts.installer import commands, core, nginx_domain, nginx_ip, nginx_shared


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
        "capture_output": True,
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


def test_core_stage_uses_shared_command_runner(monkeypatch):
    calls = []

    def fake_run_command(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(core, "run_command", fake_run_command)

    core._run(["/usr/bin/apt-get", "update"])

    assert len(calls) == 1
    assert calls[0][0] == ["/usr/bin/apt-get", "update"]
    assert "timeout" in calls[0][1]


@pytest.mark.parametrize(
    ("module", "configure_name", "configure_args"),
    [
        (
            nginx_domain,
            "configure_domain_tls",
            ("example.com", 18443, "/" + "a" * 32 + "/"),
        ),
        (
            nginx_ip,
            "configure_ip_tls",
            ("8.8.8.8", 18443, "/" + "b" * 32 + "/"),
        ),
    ],
)
def test_nginx_access_wrappers_delegate_to_shared_route_configurator(
    monkeypatch, module, configure_name, configure_args
):
    calls = []

    def fake_configure_nginx_route(*args):
        calls.append(args)
        return "/etc/nginx/site.conf", "/etc/nginx/mihomo-sub-generator/route.conf"

    monkeypatch.setattr(module, "configure_nginx_route", fake_configure_nginx_route)

    result = getattr(module, configure_name)(*configure_args)

    assert result == (
        "/etc/nginx/site.conf",
        "/etc/nginx/mihomo-sub-generator/route.conf",
    )
    expected_mode = "domain" if module is nginx_domain else "ip"
    assert calls == [(expected_mode, configure_args[0], configure_args[1], configure_args[2])]


def test_nginx_shared_stage_uses_shared_command_runner(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(commands.subprocess, "run", fake_run)

    result = nginx_shared.run_command(
        ["/usr/bin/apt-get", "update"],
        timeout=900,
        capture_output=True,
    )

    assert result.returncode == 0
    assert calls == [(
        [
            "/usr/bin/apt-get",
            "-o",
            "DPkg::Lock::Timeout=600",
            "update",
        ],
        {
            "check": True,
            "text": True,
            "capture_output": True,
            "timeout": 900,
        },
    )]
