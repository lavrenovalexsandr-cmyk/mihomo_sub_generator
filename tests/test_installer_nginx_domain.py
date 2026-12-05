from __future__ import annotations

import pytest

from scripts.installer.nginx_domain import validate_domain


def test_validate_domain_normalizes_and_rejects_invalid_values():
    assert validate_domain("Panel.Example.COM.") == "panel.example.com"
    assert validate_domain("панель.example") == "xn--80aksgi6f.example"
    for value in ("", "-bad.example.com", "bad..example.com", "localhost", "example.com/path"):
        with pytest.raises(ValueError):
            validate_domain(value)
