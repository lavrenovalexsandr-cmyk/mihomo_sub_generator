from __future__ import annotations

from scripts.installer import certbot


def test_parse_certbot_versions():
    assert certbot.parse_version("certbot 5.4.0") == (5, 4, 0)
    assert certbot.parse_version("certbot 5.8") == (5, 8, 0)
    assert certbot.parse_version("certbot version unknown") is None


def test_certificate_name_is_stable_and_does_not_expose_host():
    first = certbot.certificate_name("domain", "panel.example.net")
    second = certbot.certificate_name("domain", "panel.example.net")
    other = certbot.certificate_name("ip", "203.0.113.10")
    assert first == second
    assert first.startswith("mihomo-sub-generator-")
    assert len(first.rsplit("-", 1)[-1]) == 12
    assert "panel.example.net" not in first
    assert other != first


def test_acme_vhost_serves_only_challenge_path():
    rendered = certbot._render_acme_vhost("panel.example.net")
    assert "listen 80;" in rendered
    assert "server_name panel.example.net;" in rendered
    assert "root /var/lib/letsencrypt;" in rendered
    assert "try_files $uri =404;" in rendered
    assert "return 404;" in rendered
    assert "proxy_pass" not in rendered


def test_ip_certbot_version_requirement_is_explicit(monkeypatch):
    monkeypatch.setattr(certbot, "_install_certbot", lambda: "/usr/bin/certbot")
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    monkeypatch.setattr(
        certbot, "_run",
        lambda *args, **kwargs: type("Result", (), {"stdout": "certbot 5.3.0", "stderr": ""})(),
    )
    import pytest
    with pytest.raises(RuntimeError, match="5.4.0 or newer"):
        certbot.ensure_certbot("ip")



def test_ensure_renewal_timer_accepts_active_snap_timer(monkeypatch):
    import subprocess
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command == [certbot.SYSTEMCTL, "is-active", "--quiet", "snap.certbot.renew.timer"]:
            return subprocess.CompletedProcess(command, 0)
        if command == [certbot.SYSTEMCTL, "is-enabled", "snap.certbot.renew.timer"]:
            return subprocess.CompletedProcess(command, 0, stdout="enabled")
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(certbot.subprocess, "run", fake_run)
    assert certbot.ensure_renewal_timer() == "snap.certbot.renew.timer"
    assert len(calls) == 2


def test_ensure_renewal_timer_enables_existing_timer_after_consent(monkeypatch):
    import subprocess
    active_checks = 0
    commands = []

    def fake_run(command, **kwargs):
        nonlocal active_checks
        if command[:3] == [certbot.SYSTEMCTL, "is-active", "--quiet"]:
            active_checks += 1
            return subprocess.CompletedProcess(command, 0 if active_checks == 3 else 1)
        if command[:2] == [certbot.SYSTEMCTL, "is-enabled"]:
            return subprocess.CompletedProcess(command, 0 if commands else 1)
        if command[:2] == [certbot.SYSTEMCTL, "cat"]:
            return subprocess.CompletedProcess(command, 0 if command[-1] == "snap.certbot.renew.timer" else 1, stdout="unit")
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(certbot.subprocess, "run", fake_run)
    monkeypatch.setattr(certbot, "_run", lambda command, **kwargs: commands.append(command))
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    assert certbot.ensure_renewal_timer() == "snap.certbot.renew.timer"
    assert commands == [[certbot.SYSTEMCTL, "enable", "--now", "snap.certbot.renew.timer"]]



def test_install_certbot_defaults_to_apt(monkeypatch):
    commands = []
    detected = iter((None, "/usr/bin/certbot"))
    monkeypatch.setattr(certbot, "certbot_path", lambda: next(detected))
    monkeypatch.setattr(certbot.shutil, "which", lambda name: "/usr/bin/apt-get" if name == "apt-get" else None)
    monkeypatch.setattr(certbot, "_run", lambda command, **kwargs: commands.append(command))
    monkeypatch.setattr("builtins.input", lambda _prompt: "")

    assert certbot._install_certbot() == "/usr/bin/certbot"
    assert commands == [
        ["/usr/bin/apt-get", "update"],
        ["/usr/bin/apt-get", "install", "-y", "certbot"],
    ]


def test_port_80_listener_detects_nginx_without_regex_error(monkeypatch):
    import subprocess

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 0,
            stdout='LISTEN 0 511 0.0.0.0:80 0.0.0.0:* users:(("nginx",pid=123,fd=6))\\n',
            stderr="",
        )

    monkeypatch.setattr(certbot.subprocess, "run", fake_run)
    certbot._check_port_80_listener()


def test_port_80_listener_rejects_non_nginx_process(monkeypatch):
    import subprocess
    import pytest

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 0,
            stdout='LISTEN 0 128 0.0.0.0:80 0.0.0.0:* users:(("apache2",pid=123,fd=6))\\n',
            stderr="",
        )

    monkeypatch.setattr(certbot.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="other than Nginx"):
        certbot._check_port_80_listener()
