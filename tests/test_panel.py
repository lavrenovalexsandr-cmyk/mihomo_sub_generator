import httpx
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


def test_subscription_url_encodes_sub_id_and_preserves_query():
    url = ThreeXUI.subscription_url(
        config(),
        {"subClashEnable": True, "subClashURI": "https://assets.example.net/clash?token=abc"},
        "id/with space",
    )
    assert url == "https://assets.example.net/clash/id%2Fwith%20space?token=abc"


@pytest.mark.parametrize("port", ["0", "65536", "not-a-port"])
def test_subscription_url_rejects_invalid_port(port):
    settings = {
        "subClashEnable": True, "subDomain": "assets.example.net", "subPort": port,
        "subClashPath": "clash",
    }
    with pytest.raises(PanelError, match="port"):
        ThreeXUI.subscription_url(config(), settings, "sub-id")


def test_subscription_url_requires_clash_path_without_custom_uri():
    settings = {"subClashEnable": True, "subDomain": "assets.example.net", "subPort": 2096}
    with pytest.raises(PanelError, match="path"):
        ThreeXUI.subscription_url(config(), settings, "sub-id")


def test_subscription_url_builds_http_and_ipv6_authority():
    settings = {
        "subClashEnable": True, "subDomain": "2001:db8::1", "subPort": 80,
        "subClashPath": "/sub/",
    }
    assert ThreeXUI.subscription_url(config(), settings, "abc") == "http://[2001:db8::1]/sub/abc"


def test_load_data_authenticates_and_reads_clients_and_settings(monkeypatch):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/admin/login":
            assert request.method == "POST"
            assert request.content.decode() == "username=admin&password=secret"
            return httpx.Response(200, json={"success": True})
        if request.url.path == "/admin/panel/api/clients/list":
            return httpx.Response(200, json={"success": True, "obj": [
                {"email": "active", "subId": "sub-1", "enable": True},
                {"email": "disabled", "subId": "sub-2", "enable": False},
                {"email": "no-sub", "enable": True},
                None,
            ]})
        if request.url.path == "/admin/panel/api/setting/all":
            assert request.method == "POST"
            return httpx.Response(200, json={"success": True, "obj": {"subClashEnable": True}})
        return httpx.Response(404)

    panel = ThreeXUI(config())
    panel.client.close()
    panel.client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        clients, settings = panel.load_data()
    finally:
        panel.close()

    assert clients == [
        {"email": "active", "sub_id": "sub-1", "enabled": True},
        {"email": "disabled", "sub_id": "sub-2", "enabled": False},
        {"email": "no-sub", "sub_id": "", "enabled": True},
    ]
    assert settings == {"subClashEnable": True}
    assert [method for method, _ in calls] == ["POST", "GET", "POST"]


def test_load_data_rejects_unsuccessful_login():
    def handler(request):
        return httpx.Response(200, json={"success": False, "msg": "denied"})

    panel = ThreeXUI(config())
    panel.client.close()
    panel.client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(PanelError, match="rejected"):
            panel.load_data()
    finally:
        panel.close()


def test_load_data_rejects_unexpected_clients_response():
    def handler(request):
        if request.url.path == "/admin/login":
            return httpx.Response(200, json={"success": True})
        return httpx.Response(200, json={"success": True, "obj": {"unexpected": "shape"}})

    panel = ThreeXUI(config())
    panel.client.close()
    panel.client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(PanelError, match="clients response format"):
            panel.load_data()
    finally:
        panel.close()
