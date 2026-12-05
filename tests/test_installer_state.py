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


def test_state_records_installer_managed_nginx_files():
    state = sample_state(
        nginx_server_file="/etc/nginx/sites-enabled/panel.conf",
        nginx_include_file="/etc/nginx/mihomo-sub-generator/route.conf",
    )
    state.validate()
    assert state.to_dict()["nginx_server_file"] == "/etc/nginx/sites-enabled/panel.conf"
    assert state.to_dict()["nginx_include_file"] == "/etc/nginx/mihomo-sub-generator/route.conf"


def test_state_records_standalone_nginx_vhost_and_tls_paths():
    state = sample_state(
        nginx_config_file="/etc/nginx/sites-available/mihomo-sub-generator.conf",
        nginx_enabled_file="/etc/nginx/sites-enabled/mihomo-sub-generator.conf",
        nginx_certificate_file="/etc/letsencrypt/live/generator.example.net/fullchain.pem",
        nginx_key_file="/etc/letsencrypt/live/generator.example.net/privkey.pem",
    )
    state.validate()
    data = state.to_dict()
    assert data["nginx_config_file"].endswith("sites-available/mihomo-sub-generator.conf")
    assert data["nginx_enabled_file"].endswith("sites-enabled/mihomo-sub-generator.conf")
    assert data["nginx_certificate_file"].endswith("fullchain.pem")
    assert data["nginx_key_file"].endswith("privkey.pem")



def test_state_records_lets_encrypt_source_and_certbot_name():
    state = sample_state(
        nginx_config_file="/etc/nginx/sites-available/mihomo-sub-generator.conf",
        nginx_enabled_file="/etc/nginx/sites-enabled/mihomo-sub-generator.conf",
        nginx_certificate_file="/etc/letsencrypt/live/mihomo-sub-generator-0123456789ab/fullchain.pem",
        nginx_key_file="/etc/letsencrypt/live/mihomo-sub-generator-0123456789ab/privkey.pem",
        nginx_certificate_source="letsencrypt",
        certbot_certificate_name="mihomo-sub-generator-0123456789ab",
    )
    state.validate()
    assert state.to_dict()["nginx_certificate_source"] == "letsencrypt"


def test_state_rejects_invalid_certbot_metadata():
    with pytest.raises(ValueError, match="Certbot certificate name"):
        sample_state(
            nginx_config_file="/etc/nginx/sites-available/mihomo-sub-generator.conf",
            nginx_enabled_file="/etc/nginx/sites-enabled/mihomo-sub-generator.conf",
            nginx_certificate_file="/etc/letsencrypt/live/example/fullchain.pem",
            nginx_key_file="/etc/letsencrypt/live/example/privkey.pem",
            nginx_certificate_source="letsencrypt",
            certbot_certificate_name="example",
        ).validate()


def test_state_rejects_incomplete_standalone_nginx_metadata():
    with pytest.raises(ValueError, match="Incomplete standalone"):
        sample_state(nginx_config_file="/etc/nginx/sites-available/mihomo-sub-generator.conf").validate()
    with pytest.raises(ValueError, match="requires saved TLS"):
        sample_state(
            nginx_config_file="/etc/nginx/sites-available/mihomo-sub-generator.conf",
            nginx_enabled_file="/etc/nginx/sites-enabled/mihomo-sub-generator.conf",
        ).validate()


def test_state_rejects_mixed_legacy_route_and_standalone_vhost_metadata():
    with pytest.raises(ValueError, match="cannot coexist"):
        sample_state(
            nginx_server_file="/etc/nginx/sites-enabled/old.conf",
            nginx_include_file="/etc/nginx/mihomo-sub-generator/route.conf",
            nginx_config_file="/etc/nginx/sites-available/mihomo-sub-generator.conf",
            nginx_enabled_file="/etc/nginx/sites-enabled/mihomo-sub-generator.conf",
            nginx_certificate_file="/etc/ssl/generator/fullchain.pem",
            nginx_key_file="/etc/ssl/generator/privkey.pem",
        ).validate()


def test_ip_mode_accepts_ipv4_and_ipv6():
    sample_state(access_mode="ip", access_host="203.0.113.10").validate()
    sample_state(access_mode="ip", access_host="2001:db8::10").validate()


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


def test_state_rejects_unknown_fields_in_json():
    data = sample_state().to_dict()
    data["admin_password"] = "must-not-be-persisted-here"
    with pytest.raises(ValueError, match="unknown fields"):
        InstallState.from_dict(data)


def test_state_rejects_non_absolute_nginx_paths():
    with pytest.raises(ValueError, match="absolute path"):
        sample_state(nginx_server_file="sites-enabled/generator").validate()


def test_load_state_rejects_corrupt_json(tmp_path):
    path = tmp_path / "install.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        load_state(path)
