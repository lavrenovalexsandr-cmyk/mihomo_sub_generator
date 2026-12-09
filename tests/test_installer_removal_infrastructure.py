from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.installer import removal_executor
from scripts.installer.nginx_config import MANAGED_MARKER
from scripts.installer.removal_plan import (
    RemovalComponent,
    RemovalSelection,
    build_removal_plan,
)
from scripts.installer.removal_validation import ValidatedRemoval


def _validated(tmp_path, *components):
    plan = build_removal_plan(RemovalSelection(frozenset(components)))
    paths = {}
    nginx_dir = tmp_path / "nginx" / "conf.d"
    systemd_dir = tmp_path / "systemd"
    install_dir = tmp_path / "opt" / "mihomo-sub-generator"
    config_dir = tmp_path / "etc" / "mihomo-sub-generator"
    state_dir = tmp_path / "var" / "lib" / "mihomo-sub-generator"
    webroot = tmp_path / "var" / "lib" / "mihomo-sub-generator-acme"
    hook_dir = tmp_path / "usr" / "local" / "sbin"

    locations = {
        "managed_nginx_config": (nginx_dir / "mihomo-sub-generator-domain.conf",),
        "certbot_virtualenv": (install_dir / "certbot",),
        "letsencrypt_config_and_certificates": (config_dir / "letsencrypt",),
        "letsencrypt_work_directory": (state_dir / "letsencrypt-work",),
        "letsencrypt_logs_directory": (state_dir / "letsencrypt-logs",),
        "acme_webroot": (webroot,),
        "certificate_deploy_hook": (hook_dir / "mihomo-sub-generator-cert-deploy",),
        "certbot_renewal_service": (
            systemd_dir / "mihomo-sub-generator-certbot-renew.service",
        ),
        "certbot_renewal_timer": (
            systemd_dir / "mihomo-sub-generator-certbot-renew.timer",
        ),
    }

    for action in plan.actions:
        resource = action.resource
        if resource not in locations:
            continue
        selected = locations[resource]
        paths[resource] = selected
        for target in selected:
            target.parent.mkdir(parents=True, exist_ok=True)
            if resource == "managed_nginx_config":
                target.write_text(f"{MANAGED_MARKER}\nserver {{}}\n")
            elif resource in {
                "certbot_virtualenv", "letsencrypt_config_and_certificates",
                "letsencrypt_work_directory", "letsencrypt_logs_directory",
                "acme_webroot",
            }:
                target.mkdir(exist_ok=True)
                (target / "payload").write_text(resource)
            else:
                target.write_text(resource)

    preflight = SimpleNamespace(
        paths_for=lambda resource: paths.get(resource, ()),
        runtime_service_path=None,
    )
    return ValidatedRemoval(plan=plan, preflight=preflight), paths, nginx_dir


def _runner(calls, *, nginx_test_status=0, timer_disable_status=0):
    def run(command, **kwargs):
        calls.append(command)
        if command[-1:] == ["-t"] and command[0].endswith("/nginx"):
            status = nginx_test_status if calls.count(command) == 1 else 0
            return subprocess.CompletedProcess(command, status, "", "nginx config invalid" if status else "")
        if command[1:3] == ["is-active", "--quiet"]:
            status = 0 if command[-1] == "nginx" else 3
            return subprocess.CompletedProcess(command, status, "", "")
        if command[1:3] == ["is-enabled", "--quiet"]:
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[1:3] == ["disable", "--now"] and command[-1].endswith(".timer"):
            return subprocess.CompletedProcess(command, timer_disable_status, "", "timer disable failed")
        return subprocess.CompletedProcess(command, 0, "", "")
    return run


def _nginx_binary(tmp_path):
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir(exist_ok=True)
    binary = binary_dir / "nginx"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    return str(binary)


def test_nginx_partial_remove_deletes_only_managed_config_and_reloads(
    monkeypatch, tmp_path
):
    validated, paths, nginx_dir = _validated(
        tmp_path, RemovalComponent.NGINX_CONFIG
    )
    managed = paths["managed_nginx_config"][0]
    unrelated = nginx_dir / "unrelated.conf"
    unrelated.write_text("administrator-owned")
    nginx = _nginx_binary(tmp_path)
    monkeypatch.setattr(removal_executor, "NGINX", nginx)
    monkeypatch.setattr(removal_executor, "NGINX_CONFIG_DIR", nginx_dir)
    calls = []

    report = removal_executor.execute_application_removal(
        validated, runner=_runner(calls)
    )

    assert report.completed
    assert report.removed_resources == ("managed_nginx_config",)
    assert not managed.exists()
    assert unrelated.read_text() == "administrator-owned"
    assert [nginx, "-t"] in calls
    assert [removal_executor.SYSTEMCTL, "reload", "nginx"] in calls


def test_lets_encrypt_removal_stops_renewal_before_deleting_certificates(
    monkeypatch, tmp_path
):
    validated, paths, nginx_dir = _validated(
        tmp_path, RemovalComponent.NGINX_CONFIG, RemovalComponent.LETS_ENCRYPT
    )
    nginx = _nginx_binary(tmp_path)
    monkeypatch.setattr(removal_executor, "NGINX", nginx)
    monkeypatch.setattr(removal_executor, "NGINX_CONFIG_DIR", nginx_dir)
    calls = []

    report = removal_executor.execute_application_removal(
        validated, runner=_runner(calls)
    )

    assert report.completed
    assert set(report.removed_resources) == {
        "managed_nginx_config",
        "certbot_virtualenv",
        "letsencrypt_config_and_certificates",
        "letsencrypt_work_directory",
        "letsencrypt_logs_directory",
        "acme_webroot",
        "certificate_deploy_hook",
        "certbot_renewal_service",
        "certbot_renewal_timer",
    }
    assert all(not path.exists() for values in paths.values() for path in values)
    timer_disable = [
        removal_executor.SYSTEMCTL, "disable", "--now",
        "mihomo-sub-generator-certbot-renew.timer",
    ]
    service_stop = [
        removal_executor.SYSTEMCTL, "stop",
        "mihomo-sub-generator-certbot-renew.service",
    ]
    assert timer_disable in calls
    assert service_stop in calls
    assert calls.index(timer_disable) < calls.index([nginx, "-t"])
    assert calls.index(service_stop) < calls.index([nginx, "-t"])
    assert [removal_executor.SYSTEMCTL, "daemon-reload"] in calls


def test_renewal_stop_failure_prevents_all_infrastructure_deletion(
    monkeypatch, tmp_path
):
    validated, paths, nginx_dir = _validated(
        tmp_path, RemovalComponent.NGINX_CONFIG, RemovalComponent.LETS_ENCRYPT
    )
    nginx = _nginx_binary(tmp_path)
    monkeypatch.setattr(removal_executor, "NGINX", nginx)
    monkeypatch.setattr(removal_executor, "NGINX_CONFIG_DIR", nginx_dir)
    calls = []

    report = removal_executor.execute_application_removal(
        validated,
        runner=_runner(calls, timer_disable_status=1),
    )

    assert not report.completed
    assert "certbot_renewal_stop" in report.errors[0]
    assert "state may have changed" in report.warnings[0]
    assert all(path.exists() for values in paths.values() for path in values)
    assert [nginx, "-t"] not in calls


def test_nginx_validation_failure_restores_config_and_preserves_certificates(
    monkeypatch, tmp_path
):
    validated, paths, nginx_dir = _validated(
        tmp_path, RemovalComponent.NGINX_CONFIG, RemovalComponent.LETS_ENCRYPT
    )
    managed = paths["managed_nginx_config"][0]
    original = managed.read_text()
    certs = paths["letsencrypt_config_and_certificates"][0]
    nginx = _nginx_binary(tmp_path)
    monkeypatch.setattr(removal_executor, "NGINX", nginx)
    monkeypatch.setattr(removal_executor, "NGINX_CONFIG_DIR", nginx_dir)
    calls = []

    report = removal_executor.execute_application_removal(
        validated,
        runner=_runner(calls, nginx_test_status=1),
    )

    assert not report.completed
    assert "nginx config invalid" in report.errors[0]
    assert managed.read_text() == original
    assert certs.exists()
    assert report.removed_resources == ()


def test_infrastructure_path_changed_to_symlink_blocks_all_commands(
    tmp_path,
):
    validated, paths, _nginx_dir = _validated(
        tmp_path, RemovalComponent.NGINX_CONFIG, RemovalComponent.LETS_ENCRYPT
    )
    target = tmp_path / "outside"
    target.write_text("keep")
    certs = paths["letsencrypt_config_and_certificates"][0]
    (certs / "payload").unlink()
    certs.rmdir()
    certs.symlink_to(target)

    report = removal_executor.execute_application_removal(
        validated,
        runner=lambda *args, **kwargs: pytest.fail("commands must not run"),
    )

    assert not report.completed
    assert "symlink" in report.errors[0]
    assert target.read_text() == "keep"
    assert paths["managed_nginx_config"][0].exists()


def test_system_account_requires_ownership_check_before_any_mutation(tmp_path):
    validated, _paths, _nginx_dir = _validated(
        tmp_path,
        RemovalComponent.NGINX_CONFIG,
        RemovalComponent.LETS_ENCRYPT,
        RemovalComponent.SYSTEM_ACCOUNT,
    )

    report = removal_executor.execute_application_removal(
        validated,
        runner=lambda *args, **kwargs: pytest.fail("must not mutate"),
    )

    assert not report.completed
    assert "no successful account ownership check" in report.errors[0]
