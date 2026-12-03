from scripts.installer.preflight import (
    check_target,
    collect_checks,
    parse_os_release,
    supported_architecture,
    supported_distribution,
)


def test_parse_os_release_handles_quotes_and_comments():
    info = parse_os_release(
        '# comment\nID=debian\nVERSION_ID="12"\n'
        "PRETTY_NAME='Debian GNU/Linux 12 (bookworm)'\n"
    )
    assert info["ID"] == "debian"
    assert info["VERSION_ID"] == "12"
    assert info["PRETTY_NAME"] == "Debian GNU/Linux 12 (bookworm)"


def test_supported_distribution_matrix():
    assert supported_distribution({"ID": "ubuntu", "VERSION_ID": "24.04"})
    assert supported_distribution({"ID": "debian", "VERSION_ID": "12"})
    assert not supported_distribution({"ID": "ubuntu", "VERSION_ID": "22.04"})
    assert not supported_distribution({"ID": "linuxmint", "VERSION_ID": "22"})


def test_supported_architectures():
    assert supported_architecture("x86_64") == "amd64"
    assert supported_architecture("aarch64") == "arm64"
    assert supported_architecture("i686") is None


def test_target_ip_validation():
    assert check_target(None, "8.8.8.8").ok
    assert not check_target(None, "192.168.1.1").ok
    assert not check_target(None, "not-an-ip").ok


def test_target_domain_resolution():
    def resolver(*args, **kwargs):
        return [(None, None, None, None, ("203.0.113.10", 443))]

    result = check_target("example.com", None, resolver)
    assert result.ok
    assert "203.0.113.10" in result.detail


def test_target_rejects_bad_domain_and_both_targets():
    assert not check_target("-bad.example", None).ok
    assert not check_target("example.com", "8.8.8.8").ok


def test_collect_checks_accepts_debian_12_and_warns_when_nginx_is_missing(tmp_path):
    os_release = tmp_path / "os-release"
    os_release.write_text(
        'ID=debian\nVERSION_ID="12"\nPRETTY_NAME="Debian GNU/Linux 12"\n',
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
        python_version=(3, 11),
        command_exists=lambda name: commands.get(name),
        systemd_path=tmp_path / "systemd",
        proc_net=proc_net,
    )
    by_name = {item.name: item for item in checks}
    assert by_name["Operating system"].ok
    assert by_name["Architecture"].ok
    assert not by_name["nginx"].ok
    assert not by_name["nginx"].required
    assert by_name["Access target"].ok
    assert not by_name["Access target"].required
