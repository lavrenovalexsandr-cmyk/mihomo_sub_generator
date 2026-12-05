from datetime import datetime, timezone
import json
import stat

import pytest

from scripts.installer.state import InstallState, load_state, save_state


def sample_state(**changes):
    values = {
        "schema_version": 1,
        "access_mode": "domain",
        "access_host": "generator.example.net",
        "internal_port": 38127,
        "ui_path": "/Abcdefghijklmnopqrstuvwxyz_123456/",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    values.update(changes)
    return InstallState(**values)


def test_state_round_trips_atomically_with_restrictive_permissions(tmp_path):
    path = tmp_path / "etc" / "mihomo-sub-generator" / "install.json"
    original = sample_state()
    save_state(path, original)

    assert load_state(path) == original
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(path.parent.glob(f".{path.name}.*"))


def test_ip_mode_accepts_only_public_global_ipv4():
    sample_state(access_mode="ip", access_host="8.8.8.8").validate()
    for host in ("192.168.1.10", "203.0.113.10", "2001:4860:4860::8888"):
        with pytest.raises(ValueError):
            sample_state(access_mode="ip", access_host=host).validate()


@pytest.mark.parametrize("host", ["not-an-ip", "example", "bad host", "example..net"])
def test_ip_mode_rejects_non_ip_host(host):
    with pytest.raises(ValueError):
        sample_state(access_mode="ip", access_host=host).validate()


@pytest.mark.parametrize("port", [0, 80, 443, 65536, True])
def test_state_rejects_invalid_internal_ports(port):
    with pytest.raises(ValueError):
        sample_state(internal_port=port).validate()


@pytest.mark.parametrize("path", ["/short/", "/has space/", "/segment?query/", "//double/"])
def test_state_rejects_weak_or_invalid_ui_paths(path):
    with pytest.raises(ValueError):
        sample_state(ui_path=path).validate()


@pytest.mark.parametrize("host", ["Generator.Example.net", "generator.example.net.", "панель.example"])
def test_domain_state_requires_normalized_ascii_hostname(host):
    with pytest.raises(ValueError, match="normalized canonical form"):
        sample_state(access_host=host).validate()


def test_state_rejects_unknown_fields_in_json():
    data = sample_state().to_dict()
    data["admin_password"] = "must-not-be-persisted-here"
    with pytest.raises(ValueError, match="unknown fields"):
        InstallState.from_dict(data)


def test_state_rejects_non_absolute_nginx_paths():
    with pytest.raises(ValueError, match="absolute path"):
        sample_state(nginx_server_file="sites-enabled/generator").validate()


def test_state_records_only_dedicated_nginx_conf_d_path():
    sample_state(nginx_config_file="/etc/nginx/conf.d/mihomo-sub-generator-domain.conf").validate()
    with pytest.raises(ValueError, match="nginx_config_file"):
        sample_state(nginx_config_file="/etc/nginx/sites-enabled/default").validate()


def test_load_state_rejects_corrupt_json(tmp_path):
    path = tmp_path / "install.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        load_state(path)


def test_state_validates_optional_default_site_ownership_flag():
    sample_state(nginx_default_site_disabled=True).validate()
    sample_state(nginx_default_site_disabled=False).validate()
    with pytest.raises(ValueError, match="nginx_default_site_disabled"):
        sample_state(nginx_default_site_disabled="yes").validate()
