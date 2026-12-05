from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts.installer.nginx_config import NginxConfigManager, MANAGED_MARKER


def completed(code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def config(body="return 404;"):
    return f"{MANAGED_MARKER}\nserver {{\n    listen 8080;\n    location / {{ {body} }}\n}}\n"


def fake_nginx(tmp_path):
    """Create an executable placeholder; runner mocks all subprocess calls."""
    binary = tmp_path / "nginx"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    return str(binary)


def test_install_creates_only_managed_config_and_validates(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        return completed()
    manager = NginxConfigManager(
        nginx="/usr/sbin/nginx", systemctl="/usr/bin/systemctl",
        config_dir=conf_dir, runner=runner,
    )
    path = manager.install(conf_dir / "mihomo-sub-generator.conf", config())
    assert path.read_text().startswith(MANAGED_MARKER)
    assert calls[0] == ["/usr/sbin/nginx", "-t"]
    assert calls[1] == ["/usr/bin/systemctl", "is-active", "--quiet", "nginx"]


def test_install_refuses_existing_path_without_overwriting(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    path = conf_dir / "mihomo-sub-generator.conf"
    path.write_text("unrelated")
    manager = NginxConfigManager(config_dir=conf_dir)
    with pytest.raises(RuntimeError, match="Refusing to overwrite"):
        manager.install(path, config())
    assert path.read_text() == "unrelated"


def test_update_requires_ownership_marker(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    path = conf_dir / "site.conf"
    path.write_text("server {}")
    manager = NginxConfigManager(config_dir=conf_dir)
    with pytest.raises(RuntimeError, match="without the generator marker"):
        manager.update(path, config())


def test_update_rolls_back_when_nginx_test_fails(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    path = conf_dir / "mihomo-sub-generator.conf"
    original = config()
    path.write_text(original)
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        if command == ["/usr/sbin/nginx", "-t"] and calls.count(command) == 1:
            return completed(1, stderr="invalid config")
        return completed()
    manager = NginxConfigManager(
        nginx="/usr/sbin/nginx", systemctl="/usr/bin/systemctl",
        config_dir=conf_dir, runner=runner,
    )
    with pytest.raises(RuntimeError, match="invalid config"):
        manager.update(path, config("return 200;"))
    assert path.read_text() == original
    assert calls[-1] == ["/usr/sbin/nginx", "-t"]


def test_remove_refuses_unmanaged_file(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    path = conf_dir / "site.conf"
    path.write_text("server {}")
    manager = NginxConfigManager(config_dir=conf_dir)
    with pytest.raises(RuntimeError, match="without the generator marker"):
        manager.remove(path)
    assert path.exists()


def test_managed_path_must_be_direct_conf_d_child(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    manager = NginxConfigManager(config_dir=conf_dir)
    with pytest.raises(ValueError):
        manager.install(tmp_path / "other" / "site.conf", config())


def test_remove_deletes_only_owned_config_after_validation(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    path = conf_dir / "mihomo-sub-generator.conf"
    path.write_text(config())
    unrelated = conf_dir / "unrelated.conf"
    unrelated.write_text("server {}")
    calls = []
    nginx = fake_nginx(tmp_path)
    def runner(command, **kwargs):
        calls.append(command)
        return completed()
    manager = NginxConfigManager(
        nginx=nginx, systemctl="/usr/bin/systemctl",
        config_dir=conf_dir, runner=runner,
    )
    assert manager.remove(path) is True
    assert not path.exists()
    assert unrelated.read_text() == "server {}"
    assert calls[0] == [nginx, "-t"]


def test_remove_restores_owned_config_if_validation_fails(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    path = conf_dir / "mihomo-sub-generator.conf"
    original = config()
    path.write_text(original)
    calls = []
    nginx = fake_nginx(tmp_path)
    def runner(command, **kwargs):
        calls.append(command)
        if command == [nginx, "-t"] and calls.count(command) == 1:
            return completed(1, stderr="invalid remaining config")
        return completed()
    manager = NginxConfigManager(
        nginx=nginx, systemctl="/usr/bin/systemctl",
        config_dir=conf_dir, runner=runner,
    )
    with pytest.raises(RuntimeError, match="invalid remaining config"):
        manager.remove(path)
    assert path.read_text() == original
    assert calls[-1] == [nginx, "-t"]


def test_remove_owned_config_when_nginx_binary_is_missing(tmp_path):
    conf_dir = tmp_path / "conf.d"
    conf_dir.mkdir()
    path = conf_dir / "mihomo-sub-generator.conf"
    path.write_text(config())
    unrelated = conf_dir / "unrelated.conf"
    unrelated.write_text("server {}")
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        return completed()
    manager = NginxConfigManager(
        nginx=str(tmp_path / "nginx-missing"),
        systemctl="/usr/bin/systemctl",
        config_dir=conf_dir,
        runner=runner,
    )

    assert manager.remove(path) is True
    assert not path.exists()
    assert unrelated.read_text() == "server {}"
    assert calls == []
