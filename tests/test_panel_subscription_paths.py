import pytest

from app.panel import PanelError, ThreeXUI


def test_personal_clash_path_is_allowed_when_distinct_from_standard_path():
    ThreeXUI.validate_non_recursive_subscription_url(
        {"base_url": "https://panel.example.net/"},
        {
            "subDomain": "assets.example.net",
            "subPath": "/standard-sub/",
            "subClashPath": "/personal-clash/",
        },
        "https://assets.example.net/personal-clash/client-id",
        "https://assets.example.net/standard-sub/client-id",
    )


def test_personal_url_on_standard_subscription_path_is_rejected():
    with pytest.raises(PanelError, match="overlaps"):
        ThreeXUI.validate_non_recursive_subscription_url(
            {"base_url": "https://panel.example.net/"},
            {
                "subDomain": "assets.example.net",
                "subPath": "/standard-sub/",
                "subClashPath": "/standard-sub/",
            },
            "https://assets.example.net/standard-sub/client-id",
            "https://assets.example.net/standard-sub/client-id",
        )


def test_missing_personal_clash_path_fails_closed():
    with pytest.raises(PanelError, match="personal Clash/Mihomo path"):
        ThreeXUI.validate_non_recursive_subscription_url(
            {"base_url": "https://panel.example.net/"},
            {
                "subDomain": "assets.example.net",
            },
            "https://assets.example.net/personal-clash/client-id",
            "https://assets.example.net/standard-sub/client-id",
        )
