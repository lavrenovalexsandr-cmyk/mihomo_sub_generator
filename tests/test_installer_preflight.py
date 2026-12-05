from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.installer.preflight import (
    check_target,
    check_domain_matches_ip,
    detect_public_ipv4,
    collect_checks,
    detect_firewall,
    parse_os_release,
    supported_architecture,
    supported_distribution,
    collect_platform_checks,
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


def test_supported_distribution_matrix():
    assert supported_distribution({"ID": "ubuntu", "VERSION_ID": "24.04"})
    assert supported_distribution({"ID": "debian", "VERSION_ID": "12"})
    assert supported_distribution({"ID": "debian", "VERSION_ID": "13"})
    assert not supported_distribution({"ID": "debian", "VERSION_ID": "11"})
    assert not supported_distribution({"ID": "ubuntu", "VERSION_ID": "22.04"})
    assert not supported_distribution({"ID": "linuxmint", "VERSION_ID": "22"})


def test_supported_architecture_is_limited_to_amd64_and_arm64():
    assert supported_architecture("x86_64") == "amd64"
    assert supported_architecture("aarch64") == "arm64"
    assert supported_architecture("mipsel") is None


def test_collect_checks_reports_supported_ubuntu_and_valid_nginx(tmp_path, monkeypatch):
    os_release = tmp_path / "os-release"
    os_release.write_text(
        'ID=ubuntu\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04 LTS"\n',
        encoding="utf-8",
    )
    commands = {
        name: f"/usr/bin/{name}"
        for name in ("apt-get", "systemctl", "nginx", "openssl", "curl")
    }
    # Keep this test independent of whether the developer host has Snap Certbot.
    original_is_file = Path.is_file
    monkeypatch.setattr(
        Path,
        "is_file",
        lambda path: False if path == Path("/snap/bin/certbot") else original_is_file(path),
    )

    def fake_run(command, **kwargs):
        if command == ["/usr/bin/nginx", "-t"]:
            return subprocess.CompletedProcess(
                command, 0, stdout="", stderr="nginx: configuration file test is successful"
            )
        if command == ["/usr/bin/systemctl", "is-active", "--quiet", "nginx"]:
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        if command == ["/usr/bin/nginx", "-T"]:
            return subprocess.CompletedProcess(
                command, 0,
                stdout="server {\n listen 80;\n server_name example.test;\n}\n",
                stderr="",
            )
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
    assert by_name["apt-get"].ok
    assert by_name["Nginx configuration"].ok
    assert by_name["Nginx service"].ok
    assert by_name["Nginx topology"].ok
    assert by_name["systemd"].ok


def test_collect_checks_accepts_debian_12_and_arm64(tmp_path):
    os_release = tmp_path / "os-release"
    os_release.write_text(
        'ID=debian\nVERSION_ID="12"\nPRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\n',
        encoding="utf-8",
    )
    proc_net = tmp_path / "proc-net"
    proc_net.mkdir()
    (proc_net / "tcp").write_text("sl local_address rem_address st\n", encoding="ascii")
    (proc_net / "tcp6").write_text("sl local_address rem_address st\n", encoding="ascii")
    commands = {
        "apt-get": "/usr/bin/apt-get",
        "systemctl": "/usr/bin/systemctl",
        "openssl": "/usr/bin/openssl",
        "curl": "/usr/bin/curl",
    }
    checks = collect_checks(
        os_release_path=os_release,
        root_path=tmp_path,
        machine="aarch64",
        command_exists=lambda name: commands.get(name),
        systemd_path=tmp_path / "missing",
        proc_net=proc_net,
    )
    by_name = {item.name: item for item in checks}
    assert by_name["Operating system"].ok
    assert by_name["Architecture"].ok
    assert not by_name["nginx"].ok
    assert not by_name["nginx"].required
    assert by_name["Access target"].ok
    assert not by_name["Access target"].required


def test_collect_checks_rejects_unsupported_release_and_architecture(tmp_path):
    os_release = tmp_path / "os-release"
    os_release.write_text("ID=ubuntu\nVERSION_ID=22.04\n", encoding="utf-8")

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


def test_check_target_validates_public_ip_and_resolves_domain():
    assert check_target(None, "8.8.8.8").ok
    assert not check_target(None, "192.168.1.10").ok
    assert not check_target(None, "not-an-ip").ok

    def resolver(*args, **kwargs):
        return [(None, None, None, None, ("8.8.8.8", 443))]

    resolved = check_target("panel.example.com", None, resolver)
    assert resolved.ok
    assert "8.8.8.8" in resolved.detail

    private_resolved = check_target(
        "panel.example.com", None,
        lambda *args, **kwargs: [(None, None, None, None, ("192.168.1.10", 443))],
    )
    assert not private_resolved.ok


def test_check_target_rejects_invalid_domain_and_conflicting_arguments():
    assert not check_target("-invalid.example", None).ok
    assert not check_target("panel.example.com", "8.8.8.8").ok



def test_detect_firewall_warns_when_no_active_filtering_exists():
    commands = {
        "ufw": "/usr/sbin/ufw",
        "firewall-cmd": "/usr/bin/firewall-cmd",
        "nft": "/usr/sbin/nft",
        "iptables": "/usr/sbin/iptables",
        "ip6tables": "/usr/sbin/ip6tables",
    }

    def fake_run(command, **kwargs):
        outputs = {
            "/usr/sbin/ufw": (0, "Status: inactive\n"),
            "/usr/bin/firewall-cmd": (1, ""),
            "/usr/sbin/nft": (0, ""),
            "/usr/sbin/iptables": (0, "-P INPUT ACCEPT\n-P FORWARD ACCEPT\n"),
            "/usr/sbin/ip6tables": (0, "-P INPUT ACCEPT\n-P FORWARD ACCEPT\n"),
        }
        code, stdout = outputs[command[0]]
        return subprocess.CompletedProcess(command, code, stdout=stdout, stderr="")

    check = detect_firewall(command_exists=lambda name: commands.get(name), run=fake_run)
    assert not check.ok
    assert not check.required
    assert "UFW is installed but inactive" in check.detail
    assert "Install and configure a firewall manually" in check.detail


def test_detect_firewall_recognizes_active_ufw():
    commands = {"ufw": "/usr/sbin/ufw"}

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, stdout="Status: active\n", stderr="")

    check = detect_firewall(command_exists=lambda name: commands.get(name), run=fake_run)
    assert check.ok
    assert "UFW" in check.detail


def test_detect_firewall_recognizes_restrictive_iptables_policy():
    commands = {"iptables": "/usr/sbin/iptables"}

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 0,
            stdout="-P INPUT DROP\n-P FORWARD ACCEPT\n",
            stderr="",
        )

    check = detect_firewall(command_exists=lambda name: commands.get(name), run=fake_run)
    assert check.ok
    assert "iptables/ip6tables" in check.detail



def test_collect_platform_checks_is_shared_and_injectable(tmp_path):
    os_release = tmp_path / "os-release"
    os_release.write_text(
        'ID=ubuntu\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04 LTS"\n',
        encoding="utf-8",
    )

    checks = collect_platform_checks(
        os_release_path=os_release,
        machine="x86_64",
        python_version=(3, 11),
    )

    assert [check.name for check in checks] == [
        "Operating system", "Architecture", "Python"
    ]
    assert all(check.ok for check in checks)


def test_collect_platform_checks_can_be_strict_about_missing_os_release(tmp_path):
    missing = tmp_path / "missing-os-release"

    checks = collect_platform_checks(os_release_path=missing)
    assert not checks[0].ok

    try:
        collect_platform_checks(os_release_path=missing, strict_os_release=True)
    except OSError:
        pass
    else:
        raise AssertionError("strict platform checks must propagate unreadable os-release")



def test_detect_public_ipv4_uses_valid_global_ipv4():
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            return b"203.0.113.10"

    # TEST-NET addresses are deliberately rejected as non-global.
    assert detect_public_ipv4(lambda *args, **kwargs: Response()) is None

    class PublicResponse(Response):
        def read(self, size):
            return b"8.8.8.8"

    assert detect_public_ipv4(lambda *args, **kwargs: PublicResponse()) == "8.8.8.8"


def test_detect_public_ipv4_falls_back_when_first_endpoint_fails():
    calls = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            return b"1.1.1.1"

    def fake_urlopen(url, timeout):
        calls.append(url)
        if len(calls) == 1:
            raise OSError("network unavailable")
        return Response()

    assert detect_public_ipv4(fake_urlopen) == "1.1.1.1"
    assert len(calls) == 2


def test_check_domain_matches_ip_detects_match_and_mismatch():
    matching = check_domain_matches_ip(
        "panel.example.com", "8.8.8.8",
        lambda *args, **kwargs: [(None, None, None, None, ("8.8.8.8", 443))],
    )
    assert matching.ok
    assert "present in DNS" in matching.detail

    mismatch = check_domain_matches_ip(
        "panel.example.com", "8.8.8.8",
        lambda *args, **kwargs: [(None, None, None, None, ("1.1.1.1", 443))],
    )
    assert not mismatch.ok
    assert not mismatch.required
    assert "not present in DNS" in mismatch.detail
