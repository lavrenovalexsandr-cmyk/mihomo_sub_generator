from pathlib import Path

import pytest

from app.generator import GenerationError, provider_name, render_template

TEMPLATE = Path("templates/by_Lavrenov.yaml").read_text(encoding="utf-8")
URL = "https://assets.example.net/sub/abcdef012345"


def test_current_template_has_only_expected_markers():
    output = render_template(TEMPLATE, URL, 3600)
    assert "__" not in output
    assert f'url: "{URL}"' in output
    assert "interval: 3600" in output
    name = provider_name(URL)
    assert output.count(name) == 2


def test_provider_name_is_stable_and_distinguishes_urls_on_same_host():
    first = provider_name(URL)
    assert first == provider_name(URL)
    assert first != provider_name("https://assets.example.net/sub/different")


def test_unknown_marker_is_rejected():
    with pytest.raises(GenerationError, match="Unknown marker|Unresolved"):
        render_template(TEMPLATE + "\n# __UNAPPROVED_MARKER__\n", URL, 3600)


def test_missing_marker_is_rejected():
    with pytest.raises(GenerationError, match="Required marker is missing"):
        render_template(TEMPLATE.replace("__CLIENT_SUBSCRIPTION_URL__", "x"), URL, 3600)


@pytest.mark.parametrize("interval", [0, 59, 604801, True, "3600"])
def test_invalid_interval_is_rejected(interval):
    with pytest.raises(GenerationError):
        render_template(TEMPLATE, URL, interval)
