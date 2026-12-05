from fastapi.testclient import TestClient

from app import main


INTERNAL_SECRET = "test-internal-proxy-secret"


def template_file(tmp_path):
    path = tmp_path / "by_Lavrenov.yaml"
    path.write_text(
        "proxy-providers:\n"
        "  __DERIVED_PROVIDER_NAME__:\n"
        '    url: "__CLIENT_SUBSCRIPTION_URL__"\n'
        "    interval: __SUBSCRIPTION_UPDATE_INTERVAL__\n"
        "    path: ./providers/__DERIVED_PROVIDER_NAME__.yaml\n",
        encoding="utf-8",
    )
    return path


def test_internal_mihomo_endpoint_requires_proxy_token(monkeypatch):
    monkeypatch.setenv("APP_INTERNAL_SUBSCRIPTION_SECRET", INTERNAL_SECRET)
    response = TestClient(main.app).get("/_internal/subscription/mihomo/sub-123")
    assert response.status_code == 404


def test_internal_mihomo_endpoint_is_publicly_callable_with_internal_token(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_INTERNAL_SUBSCRIPTION_SECRET", INTERNAL_SECRET)
    monkeypatch.setenv("APP_PUBLIC_SUBSCRIPTION_INTERVAL", "7200")
    monkeypatch.setattr(main, "TEMPLATE_PATH", template_file(tmp_path))
    monkeypatch.setattr(main, "panel_data", lambda: (
        {"base_url": "https://panel.example.net/"},
        [{"email": "selected", "sub_id": "sub-123", "enabled": True}],
        {"subEnable": True, "subClashEnable": True, "subClashPath": "/clash/", "subPath": "/sub/"},
    ))
    monkeypatch.setattr(
        main.ThreeXUI,
        "subscription_url",
        staticmethod(lambda config, settings, sub_id: "https://panel.example.net/clash/" + sub_id),
    )

    response = TestClient(main.app).get(
        "/_internal/subscription/mihomo/sub-123",
        headers={"X-Generator-Internal-Token": INTERNAL_SECRET},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/yaml")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    assert 'url: "https://panel.example.net/clash/sub-123"' in response.text
    assert "interval: 7200" in response.text


def test_internal_mihomo_endpoint_rejects_unknown_sub_id(monkeypatch):
    monkeypatch.setenv("APP_INTERNAL_SUBSCRIPTION_SECRET", INTERNAL_SECRET)
    monkeypatch.setattr(main, "panel_data", lambda: (
        {}, [{"email": "known", "sub_id": "another-id", "enabled": True}], {}
    ))
    response = TestClient(main.app).get(
        "/_internal/subscription/mihomo/unknown-id",
        headers={"X-Generator-Internal-Token": INTERNAL_SECRET},
    )
    assert response.status_code == 404
    assert "unknown-id" not in response.text


def test_internal_mihomo_endpoint_rejects_disabled_or_duplicate_sub_ids(monkeypatch):
    monkeypatch.setenv("APP_INTERNAL_SUBSCRIPTION_SECRET", INTERNAL_SECRET)
    disabled = TestClient(main.app)
    monkeypatch.setattr(main, "panel_data", lambda: (
        {}, [{"email": "disabled", "sub_id": "sub-x", "enabled": False}], {}
    ))
    response = disabled.get(
        "/_internal/subscription/mihomo/sub-x",
        headers={"X-Generator-Internal-Token": INTERNAL_SECRET},
    )
    assert response.status_code == 404

    monkeypatch.setattr(main, "panel_data", lambda: (
        {}, [
            {"email": "first", "sub_id": "sub-x", "enabled": True},
            {"email": "second", "sub_id": "sub-x", "enabled": True},
        ], {}
    ))
    response = TestClient(main.app).get(
        "/_internal/subscription/mihomo/sub-x",
        headers={"X-Generator-Internal-Token": INTERNAL_SECRET},
    )
    assert response.status_code == 404


def test_internal_mihomo_endpoint_does_not_require_admin_login(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_INTERNAL_SUBSCRIPTION_SECRET", INTERNAL_SECRET)
    monkeypatch.setattr(main, "TEMPLATE_PATH", template_file(tmp_path))
    monkeypatch.setattr(main, "panel_data", lambda: (
        {"base_url": "https://panel.example.net/"}, [{"email": "selected", "sub_id": "sub-1", "enabled": True}],
        {"subEnable": True, "subClashEnable": True, "subClashPath": "/clash/", "subPath": "/sub/"},
    ))
    monkeypatch.setattr(
        main.ThreeXUI,
        "subscription_url",
        staticmethod(lambda config, settings, sub_id: "https://panel.example.net/clash/" + sub_id),
    )
    monkeypatch.delenv("APP_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("APP_ADMIN_PASSWORD", raising=False)

    response = TestClient(main.app).get(
        "/_internal/subscription/mihomo/sub-1",
        headers={"X-Generator-Internal-Token": INTERNAL_SECRET},
    )
    assert response.status_code == 200
