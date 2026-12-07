from __future__ import annotations

import os
import subprocess

import pytest

from scripts.installer import nginx_common


def test_validate_app_settings_accepts_valid_values_and_rejects_invalid_values():
    nginx_common.validate_app_settings(38127, "/abcdefghijklmnopqrstuvwxyz123456/")
    for port, path in (
        (80, "/abcdefghijklmnopqrstuvwxyz123456/"),
        (38127, "/bad"),
        (True, "/abcdefghijklmnopqrstuvwxyz123456/"),
    ):
        with pytest.raises(ValueError):
            nginx_common.validate_app_settings(port, path)


def test_render_deploy_hook_is_shared_and_complete():
    hook = nginx_common.render_deploy_hook()
    assert hook == (
        "#!/bin/sh\nset -eu\n/usr/sbin/nginx -t\n"
        "/usr/bin/systemctl reload nginx\n"
    )


def test_write_atomic_replaces_file_and_applies_mode(tmp_path):
    target = tmp_path / "managed.conf"
    target.write_text("old")
    nginx_common.write_atomic(target, "new", 0o600)
    assert target.read_text() == "new"
    assert target.stat().st_mode & 0o777 == 0o600


def test_ensure_paths_absent_reports_conflicting_path(tmp_path):
    existing = tmp_path / "existing"
    existing.write_text("keep")
    with pytest.raises(RuntimeError, match="conflict"):
        nginx_common.ensure_paths_absent((tmp_path / "missing", existing), "path conflict")
    assert existing.read_text() == "keep"


def test_create_acme_directories_tracks_created_paths(tmp_path):
    (tmp_path / "etc").mkdir()
    (tmp_path / "var").mkdir()
    config = tmp_path / "etc" / "letsencrypt"
    work = tmp_path / "var" / "work"
    logs = tmp_path / "var" / "logs"
    webroot = tmp_path / "acme"
    created = []
    original_umask = os.umask(0o077)
    try:
        nginx_common.create_acme_directories(config, work, logs, webroot, created)
    finally:
        os.umask(original_umask)

    assert config.is_dir() and work.is_dir() and logs.is_dir() and webroot.is_dir()
    well_known = webroot / ".well-known"
    challenge = well_known / "acme-challenge"
    assert challenge.is_dir()
    assert config.stat().st_mode & 0o777 == 0o700
    assert work.stat().st_mode & 0o777 == 0o700
    assert logs.stat().st_mode & 0o777 == 0o700
    assert webroot.stat().st_mode & 0o777 == 0o755
    assert well_known.stat().st_mode & 0o777 == 0o755
    assert challenge.stat().st_mode & 0o777 == 0o755
    assert created == [config, work, logs, webroot, well_known]


def test_run_checked_converts_command_errors_to_runtime_error():
    def failing_runner(command, **kwargs):
        raise subprocess.CalledProcessError(2, command, stderr="first line\nlast detail")

    with pytest.raises(RuntimeError, match="last detail"):
        nginx_common.run_checked(["nginx", "-t"], runner=failing_runner)


def test_install_renewal_units_uses_shared_service_and_timer_generation(tmp_path):
    certbot = tmp_path / "certbot"
    service_path = tmp_path / "renew.service"
    timer_path = tmp_path / "renew.timer"
    created = []
    writes = {}
    commands = []

    def write_file(path, content, mode=0o644):
        writes[path] = (content, mode)

    def runner(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    nginx_common.install_renewal_units(
        certbot,
        created,
        le_args=["--config-dir", "/etc/example"],
        service_path=service_path,
        timer_path=timer_path,
        systemctl="/usr/bin/systemctl",
        service_description="Renew example TLS certificate",
        timer_description="Daily example TLS renewal check",
        write_file=write_file,
        runner=runner,
    )
    assert created == [service_path, timer_path]
    assert str(certbot) in writes[service_path][0]
    assert "--config-dir /etc/example renew --quiet" in writes[service_path][0]
    assert "OnCalendar=daily" in writes[timer_path][0]
    assert commands == [
        ["/usr/bin/systemctl", "daemon-reload"],
        ["/usr/bin/systemctl", "enable", "--now", "renew.timer"],
    ]


def test_nginx_path_quotes_special_characters_and_rejects_newlines():
    assert nginx_common.nginx_path("/etc/letsencrypt/live/panel/fullchain.pem") == "/etc/letsencrypt/live/panel/fullchain.pem"
    assert nginx_common.nginx_path("/etc/my cert/fullchain.pem") == '"/etc/my cert/fullchain.pem"'
    with pytest.raises(ValueError, match="newline"):
        nginx_common.nginx_path("/etc/certs/\\nfullchain.pem")
