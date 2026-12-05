import pytest

from app.panel import PanelError, ThreeXUI


def test_standard_subscription_url_uses_custom_sub_uri():
    url = ThreeXUI.standard_subscription_url(
        {"base_url": "https://panel.example.net/"},
        {
            "subEnable": True,
            "subURI": "https://assets.example.net/custom-sub/",
            "subPath": "/sub/",
        },
        "client-id",
    )
    assert url == "https://assets.example.net/custom-sub/client-id"


def test_standard_subscription_url_builds_from_sub_path_and_tls_settings():
    url = ThreeXUI.standard_subscription_url(
        {"base_url": "http://127.0.0.1:2053/"},
        {
            "subEnable": "true",
            "subDomain": "assets.example.net",
            "subPort": "443",
            "subPath": "/raw-sub/",
            "subCertFile": "/etc/ssl/sub.crt",
            "subKeyFile": "/etc/ssl/sub.key",
        },
        "client-id",
    )
    assert url == "https://assets.example.net/raw-sub/client-id"


def test_standard_subscription_url_keeps_non_default_port():
    url = ThreeXUI.standard_subscription_url(
        {"base_url": "https://panel.example.net/"},
        {
            "subEnable": True,
            "subDomain": "assets.example.net",
            "subPort": 2096,
            "subPath": "/sub/",
        },
        "client-id",
    )
    assert url == "http://assets.example.net:2096/sub/client-id"


def test_standard_subscription_url_rejects_disabled_or_missing_path():
    with pytest.raises(PanelError, match="disabled"):
        ThreeXUI.standard_subscription_url(
            {"base_url": "https://panel.example.net/"},
            {"subEnable": False, "subPath": "/sub/"},
            "client-id",
        )

    with pytest.raises(PanelError, match="standard subscription path"):
        ThreeXUI.standard_subscription_url(
            {"base_url": "https://panel.example.net/"},
            {"subEnable": True},
            "client-id",
        )
