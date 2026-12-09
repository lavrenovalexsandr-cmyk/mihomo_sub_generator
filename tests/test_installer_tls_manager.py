from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from scripts.installer import tls_manager


class FakeNginxConfigManager:
    def __init__(self):
        self.installed = []
        self.updated = []
        self.removed = []

    def install(self, path, content):
        self.installed.append((path, content))

    def update(self, path, content):
        self.updated.append((path, content))

    def remove(self, path):
        self.removed.append(path)


def test_configure_tls_reuses_selected_certificate_without_acme(
    tmp_path, monkeypatch
):
    nginx = tmp_path / "nginx"
    systemctl = tmp_path / "systemctl"
    nginx.touch()
    systemctl.touch()

    managed_conf = tmp_path / "mihomo.conf"
    certificate = tmp_path / "custom-fullchain.pem"
    private_key = tmp_path / "custom-privkey.pem"
    selected = SimpleNamespace(
        certificate=certificate,
        private_key=private_key,
    )
    config_manager = FakeNginxConfigManager()
    calls = []

    monkeypatch.setattr(
        tls_manager.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 1),
    )

    def runner(command, *, timeout=300):
        calls.append((command, timeout))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    result = tls_manager.configure_tls(
        host="panel.example.com",
        mode="domain",
        nginx_binary=str(nginx),
        systemctl=str(systemctl),
        apt_get="/usr/bin/apt-get",
        managed_conf=managed_conf,
        le_config_dir=tmp_path / "letsencrypt",
        le_work_dir=tmp_path / "letsencrypt-work",
        le_logs_dir=tmp_path / "letsencrypt-logs",
        webroot=tmp_path / "acme-webroot",
        deploy_hook=tmp_path / "cert-deploy",
        renew_service=tmp_path / "renew.service",
        renew_timer=tmp_path / "renew.timer",
        le_args=["--config-dir", str(tmp_path / "letsencrypt")],
        runner=runner,
        select_certificate=lambda mode, host: (_ for _ in ()).throw(
            AssertionError("interactive selection must be skipped for a preselected certificate")
        ),
        selected_certificate=selected,
        check_topology=lambda: calls.append(("topology", 0)),
        render_http=lambda: "http config",
        render_https=lambda **kwargs: (
            calls.append(("render_https", kwargs)) or "https config"
        ),
        install_certbot=lambda: (_ for _ in ()).throw(
            AssertionError("Certbot must not run when a custom certificate is selected")
        ),
        build_certbot_args=lambda certbot: [],
        issue_certificate=lambda certbot, args, host: None,
        validate_certificate=lambda cert, host: None,
        build_probe=lambda use_letsencrypt: ["curl", "probe", str(use_letsencrypt)],
        install_renewal=lambda certbot, files: None,
        render_deploy_hook=lambda: "#!/bin/sh\n",
        config_manager=config_manager,
    )

    assert result == managed_conf
    assert config_manager.installed == [(managed_conf, "https config")]
    assert config_manager.updated == []
    assert config_manager.removed == []
    assert ("topology", 0) in calls
    render_call = next(call for call in calls if isinstance(call, tuple) and call[0] == "render_https")
    assert render_call[1] == {
        "certificate": certificate,
        "private_key": private_key,
        "acme_enabled": False,
    }
    assert calls[-1] == (["curl", "probe", "False"], 20)
    assert not (tmp_path / "letsencrypt").exists()
