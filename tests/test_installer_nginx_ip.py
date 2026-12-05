from __future__ import annotations

import pytest

from scripts.installer.nginx_ip import validate_ipv4


def test_validate_ipv4_accepts_only_public_ipv4():
    assert validate_ipv4("89.125.129.24") == "89.125.129.24"
    for value in ("192.168.1.2", "2001:4860:4860::8888", "not-an-ip"):
        with pytest.raises(ValueError):
            validate_ipv4(value)
