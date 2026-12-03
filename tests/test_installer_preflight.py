from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.installer.preflight import (
    collect_checks,
    parse_os_release,
    supported_architecture,
)


def test_parse_os_release_handles_quotes_and_comments():
    parsed = parse_os_release(
        '# comment\nID=ubuntu\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04 LTS"\n'
    )
    assert parsed == {
        "ID": "ubuntu",
        "VERSION_ID": "24.04",
        "PRETTY_NAME": "Ubuntu 24.04 LTS",
    }


def test_supported_architecture_is_limited_to_amd64_and_arm64():
    assert supported_architecture("x86_64") == "amd64"
    assert supported_architecture("aarch64") == "arm64"
    assert supported_architecture("mipsel") is None


def test_collect_checks_reports_supported_ubuntu_and_valid_nginx(tmp_path):
    os_release = tmp_path / "os-release"
    os_release.write_text(
        'ID=ubuntu\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04 LTS"\n',
        encoding="utf-8",
    )
    commands = {name: f"/usr/bin/{name}" for name in ("systemctl", "nginx", "openssl", "curl")}

    def fake_run(command, **kwargs):
        if command == ["/usr/bin/nginx", "-t"]:
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="nginx: configuration file test is successful")
        if command == ["/usr/bin/systemctl", "is-active", "--quiet", "nginx"]:
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected command: {command}")

    checks = collect_checks(
        os_release_path=os_release,
        root_path=tmp_path,
        machine="x86_64",
        command_exists=lambda name: commands.get(name),
        run=fake_run,
        systemd_path=tmp_path,
    )
    by_name = {item.name: item for item in checks}
    assert by_name["Operating system"].ok
    assert by_name["Architecture"].ok
    assert by_name["Nginx configuration"].ok
    assert by_name["systemd"].ok


def test_collect_checks_rejects_unsupported_os_and_architecture(tmp_path):
    os_release = tmp_path / "os-release"
    os_release.write_text("ID=debian\nVERSION_ID=12\n", encoding="utf-8")

    checks = collect_checks(
        os_release_path=os_release,
        root_path=tmp_path,
        machine="mipsel",
        command_exists=lambda _: None,
        systemd_path=tmp_path / "missing",
    )
    by_name = {item.name: item for item in checks}
    assert not by_name["Operating system"].ok
    assert not by_name["Architecture"].ok
    assert not by_name["Nginx configuration"].ok
