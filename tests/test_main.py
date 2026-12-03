from fastapi.testclient import TestClient

from app import main


def auth_env(monkeypatch):
    monkeypatch.setenv("APP_ADMIN_USERNAME", "tester")
    monkeypatch.setenv("APP_ADMIN_PASSWORD", "admin-password")
    monkeypatch.setenv("APP_CSRF_SECRET", "csrf-secret")


def client():
    return TestClient(main.app, follow_redirects=False)


def test_admin_pages_require_basic_auth(monkeypatch):
    auth_env(monkeypatch)
    response = client().get("/")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Basic"


def test_home_page_is_available_to_authenticated_admin(monkeypatch):
    auth_env(monkeypatch)
    monkeypatch.setattr(main, "get_panel", lambda: None)
    response = client().get("/", auth=("tester", "admin-password"))
    assert response.status_code == 200
    assert "Подключение к 3x-ui" in response.text


def test_clients_page_lists_only_enabled_clients_with_subscription_ids(monkeypatch):
    auth_env(monkeypatch)
    monkeypatch.setattr(main, "panel_data", lambda: (
        {}, [
            {"email": "enabled", "sub_id": "sub-1", "enabled": True},
            {"email": "disabled", "sub_id": "sub-2", "enabled": False},
            {"email": "without-sub", "sub_id": "", "enabled": True},
        ],
        {"subClashEnable": True, "subClashPath": "/clash"},
    ))
    response = client().get("/clients", auth=("tester", "admin-password"))
    assert response.status_code == 200
    assert 'value="enabled"' in response.text
    assert "disabled" not in response.text
    assert "without-sub" not in response.text


def test_generate_returns_rendered_yaml_for_selected_client(monkeypatch, tmp_path):
    auth_env(monkeypatch)
    template = (
        "proxy-providers:\n"
        "  __DERIVED_PROVIDER_NAME__:\n"
        '    url: "__CLIENT_SUBSCRIPTION_URL__"\n'
        "    interval: __SUBSCRIPTION_UPDATE_INTERVAL__\n"
        "    path: ./providers/__DERIVED_PROVIDER_NAME__.yaml\n"
    )
    template_path = tmp_path / "template.yaml"
    template_path.write_text(template, encoding="utf-8")
    monkeypatch.setattr(main, "TEMPLATE_PATH", template_path)
    monkeypatch.setattr(main, "OUTPUT_DIR", tmp_path / "generated")
    monkeypatch.setattr(main, "verify_csrf", lambda token: None)
    monkeypatch.setattr(main, "panel_data", lambda: (
        {"base_url": "https://panel.example.net/"},
        [{"email": "selected", "sub_id": "sub-123", "enabled": True}],
        {"subClashEnable": True},
    ))
    monkeypatch.setattr(
        main.ThreeXUI,
        "subscription_url",
        staticmethod(lambda config, settings, sub_id: "https://assets.example.net/sub/" + sub_id),
    )

    response = client().post(
        "/generate",
        data={"client_email": "selected", "interval": "7200", "csrf_token": "test-token"},
        auth=("tester", "admin-password"),
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/yaml")
    body = response.content.decode("utf-8")
    assert 'url: "https://assets.example.net/sub/sub-123"' in body
    assert "interval: 7200" in body
    assert "__" not in body
    generated = list((tmp_path / "generated").glob("*.yaml"))
    assert len(generated) == 1
    assert generated[0].read_text(encoding="utf-8") == body


def test_generate_rejects_unknown_client(monkeypatch):
    auth_env(monkeypatch)
    monkeypatch.setattr(main, "verify_csrf", lambda token: None)
    monkeypatch.setattr(main, "panel_data", lambda: (
        {}, [{"email": "known", "sub_id": "sub-1", "enabled": True}], {}
    ))
    response = client().post(
        "/generate",
        data={"client_email": "unknown", "interval": "3600", "csrf_token": "test-token"},
        auth=("tester", "admin-password"),
    )
    assert response.status_code == 400
    assert "Клиент не найден" in response.text


def test_generate_rejects_disabled_or_missing_subscription_id(monkeypatch):
    auth_env(monkeypatch)
    monkeypatch.setattr(main, "verify_csrf", lambda token: None)
    monkeypatch.setattr(main, "panel_data", lambda: (
        {}, [{"email": "disabled", "sub_id": "sub-1", "enabled": False}], {}
    ))
    response = client().post(
        "/generate",
        data={"client_email": "disabled", "interval": "3600", "csrf_token": "test-token"},
        auth=("tester", "admin-password"),
    )
    assert response.status_code == 400
    assert "отключён или не имеет subId" in response.text


def test_csrf_token_accepts_valid_token_and_rejects_tampering(monkeypatch):
    auth_env(monkeypatch)
    token = main.make_csrf_token()
    main.verify_csrf(token)
    timestamp, _ = token.split(".", 1)
    try:
        main.verify_csrf(timestamp + ".invalid")
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 403
    else:
        raise AssertionError("Tampered CSRF token was accepted")
