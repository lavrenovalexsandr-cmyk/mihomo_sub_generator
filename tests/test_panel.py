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


def make_panel(handler):
    panel = ThreeXUI(config())
    panel.client.close()
    panel.client = httpx.Client(transport=httpx.MockTransport(handler))
    return panel


def test_get_wraps_http_errors_as_panel_error():
    panel = make_panel(lambda request: httpx.Response(503))
    try:
        with pytest.raises(PanelError, match="read request failed"):
            panel._get("clients/list")
    finally:
        panel.close()


def test_get_wraps_invalid_json_as_panel_error():
    panel = make_panel(lambda request: httpx.Response(200, text="not-json"))
    try:
        with pytest.raises(PanelError, match="read request failed"):
            panel._get("clients/list")
    finally:
        panel.close()


def test_get_rejects_unsuccessful_api_response():
    panel = make_panel(
        lambda request: httpx.Response(200, json={"success": False, "msg": "failed"})
    )
    try:
        with pytest.raises(PanelError, match="unsuccessful response"):
            panel._get("clients/list")
    finally:
        panel.close()


def test_post_read_rejects_unsuccessful_settings_response():
    panel = make_panel(
        lambda request: httpx.Response(200, json={"success": False, "msg": "failed"})
    )
    try:
        with pytest.raises(PanelError, match="unsuccessful settings response"):
            panel._post_read("setting/all")
    finally:
        panel.close()


def test_post_read_rejects_non_object_settings():
    panel = make_panel(lambda request: httpx.Response(200, json={"success": True, "obj": []}))
    try:
        with pytest.raises(PanelError, match="settings response format"):
            panel.load_data()
    finally:
        panel.close()


def test_load_data_accepts_clients_nested_in_clients_key():
    def handler(request):
        if request.url.path == "/admin/login":
            return httpx.Response(200, json={"success": True})
        if request.url.path.endswith("/clients/list"):
            return httpx.Response(200, json={"success": True, "obj": {"clients": [
                {"comment": "fallback-name", "subId": "id-1", "enable": True},
                {"subId": "id-2"},
            ]}})
        return httpx.Response(200, json={"success": True, "obj": {}})

    panel = make_panel(handler)
    try:
        clients, _ = panel.load_data()
    finally:
        panel.close()

    assert clients == [
        {"email": "fallback-name", "sub_id": "id-1", "enabled": True},
        {"email": "unnamed", "sub_id": "id-2", "enabled": False},
    ]


@pytest.mark.parametrize("custom_uri", [
    "ftp://assets.example.net/sub",
    "https:///missing-host",
    "/relative/subscription",
])
def test_subscription_url_rejects_invalid_custom_uri(custom_uri):
    with pytest.raises(PanelError, match="invalid Clash/Mihomo subscription URL"):
        ThreeXUI.subscription_url(
            config(), {"subClashEnable": True, "subClashURI": custom_uri}, "sub-id"
        )
