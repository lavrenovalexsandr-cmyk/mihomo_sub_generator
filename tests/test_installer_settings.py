from __future__ import annotations

from scripts.installer import (
    certificates,
    commands,
    core,
    nginx_common,
    nginx_config,
    nginx_domain,
    nginx_ip,
    remove,
    settings,
    state,
)


def test_application_names_and_paths_have_one_shared_source():
    assert core.APP_NAME == remove.APP_NAME == settings.APP_NAME
    assert core.SERVICE_NAME == settings.SERVICE_NAME
    assert core.SERVICE_USER == settings.SERVICE_USER
    assert core.SERVICE_GROUP == settings.SERVICE_GROUP

    assert core.INSTALL_DIR == remove.INSTALL_DIR == settings.INSTALL_DIR
    assert core.STATE_DIR == remove.STATE_DIR == settings.STATE_DIR
    assert core.CONFIG_DIR == remove.CONFIG_DIR == settings.CONFIG_DIR
    assert core.STATE_FILE == remove.STATE_FILE == settings.STATE_FILE
    assert core.ENV_FILE == settings.ENV_FILE
    assert core.UNIT_FILE == remove.UNIT_FILE == settings.UNIT_FILE


def test_nginx_and_acme_paths_are_shared_by_both_modes_and_removal():
    shared_paths = (
        "NGINX",
        "SYSTEMCTL",
        "CERTBOT_VENV",
        "WEBROOT",
        "LE_CONFIG_DIR",
        "LE_WORK_DIR",
        "LE_LOGS_DIR",
        "DEPLOY_HOOK",
        "RENEW_SERVICE",
        "RENEW_TIMER",
    )
    for name in shared_paths:
        expected = getattr(settings, name)
        assert getattr(nginx_common, name) == expected
        assert getattr(nginx_ip, name) == expected
        assert getattr(nginx_domain, name) == expected
        if hasattr(remove, name):
            assert getattr(remove, name) == expected

    assert nginx_ip.MANAGED_CONF == settings.NGINX_IP_MANAGED_CONF
    assert nginx_domain.MANAGED_CONF == settings.NGINX_DOMAIN_MANAGED_CONF
    assert remove.NGINX_CONFIGS == settings.NGINX_MANAGED_CONFIGS
    assert nginx_config.DEFAULT_CONFIG_DIR == settings.NGINX_CONFIG_DIR
    assert nginx_config.MANAGED_MARKER == settings.MANAGED_MARKER
    assert settings.MANAGED_MARKER == "# Managed by mihomo-sub-generator. Do not edit."
    assert state.NGINX_CONFIG_DIR == settings.NGINX_CONFIG_DIR


def test_shared_executable_paths_are_used_by_consumers():
    assert commands.APT_GET == settings.APT_GET
    assert core.APT_GET == settings.APT_GET
    assert certificates.OPENSSL == settings.OPENSSL
    assert nginx_ip.OPENSSL == nginx_domain.OPENSSL == settings.OPENSSL
    assert nginx_ip.CURL == nginx_domain.CURL == settings.CURL


def test_ip_and_domain_use_one_staging_switch(monkeypatch):
    assert settings.USE_LETSENCRYPT_STAGING is True
    assert nginx_ip.settings is settings
    assert nginx_domain.settings is settings

    monkeypatch.setattr(settings, "USE_LETSENCRYPT_STAGING", True)
    assert nginx_ip._curl_tls_args() == ["--insecure"]
    assert nginx_domain._curl_tls_args() == ["--insecure"]

    monkeypatch.setattr(settings, "USE_LETSENCRYPT_STAGING", False)
    assert nginx_ip._curl_tls_args() == []
    assert nginx_domain._curl_tls_args() == []


def test_letsencrypt_arguments_are_built_once_for_both_modes():
    assert nginx_ip.LE_ARGS is nginx_common.LE_ARGS
    assert nginx_domain.LE_ARGS is nginx_common.LE_ARGS
    assert nginx_common.LE_ARGS == [
        "--config-dir", str(settings.LE_CONFIG_DIR),
        "--work-dir", str(settings.LE_WORK_DIR),
        "--logs-dir", str(settings.LE_LOGS_DIR),
    ]
