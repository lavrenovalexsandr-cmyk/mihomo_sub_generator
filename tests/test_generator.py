from pathlib import Path

import pytest

from app.generator import GenerationError, provider_name, render_template

TEMPLATE = Path("templates/by_Lavrenov.yaml").read_text(encoding="utf-8")
URL = "https://assets.example.net/sub/abcdef012345"


def test_current_template_has_only_expected_markers():
    assert TEMPLATE.count("__CLIENT_SUBSCRIPTION_URL__") == 1
    assert TEMPLATE.count("__SUBSCRIPTION_UPDATE_INTERVAL__") == 1
    assert TEMPLATE.count("__DERIVED_PROVIDER_NAME__") == 2
    output = render_template(TEMPLATE, URL, 3600)
    assert "__" not in output
    assert f'url: "{URL}"' in output
    assert "interval: 3600" in output
    assert output.count(provider_name(URL)) == 2


def test_replacement_does_not_change_any_other_template_text():
    name = provider_name(URL)
    expected = TEMPLATE.replace("__CLIENT_SUBSCRIPTION_URL__", URL)
    expected = expected.replace("__SUBSCRIPTION_UPDATE_INTERVAL__", "3600")
    expected = expected.replace("__DERIVED_PROVIDER_NAME__", name)
    assert render_template(TEMPLATE, URL, 3600) == expected


def test_provider_name_is_stable_and_distinguishes_urls_on_same_host():
    assert provider_name(URL) == provider_name(URL)
    assert provider_name(URL) != provider_name("https://assets.example.net/sub/different")


def test_unknown_marker_is_rejected():
    with pytest.raises(GenerationError, match="Unresolved or unknown marker"):
        render_template(TEMPLATE + "\n# __UNAPPROVED_MARKER__\n", URL, 3600)


def test_missing_marker_is_rejected():
    with pytest.raises(GenerationError, match="Expected 1 occurrence"):
        render_template(TEMPLATE.replace("__CLIENT_SUBSCRIPTION_URL__", "x"), URL, 3600)


@pytest.mark.parametrize("interval", [0, 59, 604801, True, "3600"])
def test_invalid_interval_is_rejected(interval):
    with pytest.raises(GenerationError):
        render_template(TEMPLATE, URL, interval)


@pytest.mark.parametrize("url", ["", "ftp://example.com/sub", 'https://x/y"z', "https://x/a\\nb"])
def test_invalid_subscription_url_is_rejected(url):
    with pytest.raises(GenerationError):
        render_template(TEMPLATE, url, 3600)
