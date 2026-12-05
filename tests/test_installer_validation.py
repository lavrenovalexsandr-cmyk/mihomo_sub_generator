import pytest

from scripts.installer.validation import normalize_domain, validate_public_ipv4


def test_normalize_domain_returns_lowercase_ascii_idna_fqdn():
    assert normalize_domain(" Panel.Example.COM. ") == "panel.example.com"
    assert normalize_domain("панель.example") == "xn--80aksgi6f.example"


@pytest.mark.parametrize(
    "value",
    ["", "localhost", "-bad.example.com", "bad..example.com", "example.com/path", "a" * 64 + ".com"],
)
def test_normalize_domain_rejects_invalid_fqdn(value):
    with pytest.raises(ValueError):
        normalize_domain(value)


def test_validate_public_ipv4_returns_canonical_public_address():
    assert validate_public_ipv4("8.8.8.8") == "8.8.8.8"
    assert validate_public_ipv4("89.125.129.24") == "89.125.129.24"


@pytest.mark.parametrize(
    "value",
    ["not-an-ip", "192.168.1.10", "203.0.113.10", "2001:4860:4860::8888"],
)
def test_validate_public_ipv4_rejects_invalid_or_non_global_ipv4(value):
    with pytest.raises(ValueError):
        validate_public_ipv4(value)
