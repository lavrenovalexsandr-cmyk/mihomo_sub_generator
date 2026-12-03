import pytest

from app.panel import PanelError, ThreeXUI


def config():
    return {"base_url": "https://panel.example.net/admin/", "api_path": "/panel/api",
            "username": "admin", "password": "secret"}


def test_subscription_url_uses_panel_clash_uri_when_configured():
    url = ThreeXUI.subscription_url(
        config(),
        {"subClashEnable": True, "subClashURI": "https://assets.example.net:2096/clash/"},
        "client-sub-id",
    )
    assert url == "https://assets.example.net:2096/clash/client-sub-id"


def test_subscription_url_uses_subscription_settings_when_custom_uri_is_empty():
    url = ThreeXUI.subscription_url(
        config(),
        {"subClashEnable": "true", "subClashURI": "", "subDomain": "assets.example.net",
         "subPort": "2096", "subCertFile": "/cert.pem", "subKeyFile": "/key.pem",
         "subClashPath": "/clash/"},
        "client-sub-id",
    )
    assert url == "https://assets.example.net:2096/clash/client-sub-id"


def test_subscription_url_requires_clash_subscription_enabled():
    with pytest.raises(PanelError, match="disabled"):
        ThreeXUI.subscription_url(config(), {"subClashEnable": False}, "sub-id")


def test_subscription_url_requires_sub_id():
    with pytest.raises(PanelError, match="subscription ID"):
        ThreeXUI.subscription_url(config(), {"subClashEnable": True}, "")
