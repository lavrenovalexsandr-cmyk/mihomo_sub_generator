import pytest
from fastapi.testclient import TestClient

from app import main


def auth_env(monkeypatch):
    monkeypatch.setenv("APP_ADMIN_USERNAME", "tester")
    monkeypatch.setenv("APP_ADMIN_PASSWORD", "admin-password")
    monkeypatch.setenv("APP_CSRF_SECRET", "csrf-secret")


class LoginTestClient(TestClient):
    def request(self, method, url, **kwargs):
        # Older functional tests passed HTTP Basic credentials; authentication
        # is now established once through the real login form and session cookie.
        kwargs.pop("auth", None)
        return super().request(method, url, **kwargs)


def client():
    test_client = LoginTestClient(main.app, follow_redirects=False)
    username = __import__("os").getenv("APP_ADMIN_USERNAME")
    password = __import__("os").getenv("APP_ADMIN_PASSWORD")
    if username and password:
        response = test_client.post(
            "/login",
            data={
                "username": username,
                "password": password,
                "csrf_token": main.make_csrf_token(),
                "next": "/",
            },
        )
        assert response.status_code == 303
    return test_client


def test_public_root_does_not_redirect_to_secret_admin_path(monkeypatch):
    auth_env(monkeypatch)
    response = TestClient(main.app, follow_redirects=False).get("/")
    assert response.status_code == 404
    assert "location" not in response.headers
    assert "mshg-random-secret" not in response.text
    assert response.headers["cache-control"] == "no-store"
    login_page = TestClient(main.app).get("/login")
    assert login_page.status_code == 200
    assert 'name="username"' in login_page.text
    assert 'name="password"' in login_page.text


def test_root_opens_generation_page_and_settings_are_separate(monkeypatch):
    auth_env(monkeypatch)
    monkeypatch.setattr(main, "get_panel", lambda: None)
    test_client = client()
    response = test_client.get("/", auth=("tester", "admin-password"))
    assert response.status_code == 404
    assert "location" not in response.headers

    generation = test_client.get("/clients")
    assert generation.status_code == 200
    assert "Сначала настройте подключение к 3x-ui" in generation.text
    assert 'href="/settings"' in generation.text

    settings = test_client.get("/settings")
    assert settings.status_code == 200
    assert "Подключение к 3x-ui" in settings.text
    assert 'name="api_token"' in settings.text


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
    assert '<option value="disabled">' not in response.text
    assert "without-sub" not in response.text
    assert 'name="template_name"' in response.text
    assert 'id="copy-subscription"' in response.text
    assert 'id="download-yaml"' in response.text
    assert "Скачать YAML" in response.text
    assert "Скопировать общую ссылку подписки" in response.text
    assert "Сгенерировать" in response.text
    assert response.text.index('for="template_name"') < response.text.index('for="client_email"')
    assert response.text.index('for="client_email"') < response.text.index('for="interval"')
    assert response.text.index('id="generate-config"') < response.text.index('id="download-yaml"')
    assert response.text.index('id="download-yaml"') < response.text.index('id="copy-subscription"')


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
        data={"client_email": "selected", "interval": "7200", "template_name": "template.yaml", "csrf_token": "test-token"},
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


def test_missing_admin_configuration_returns_service_unavailable(monkeypatch):
    monkeypatch.delenv("APP_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("APP_ADMIN_PASSWORD", raising=False)
    response = client().get("/", auth=("any-user", "any-password"))
    assert response.status_code == 503


def test_settings_saves_normalized_panel_url(monkeypatch):
    auth_env(monkeypatch)
    saved = {}
    monkeypatch.setattr(main, "get_panel", lambda: None)
    monkeypatch.setattr(main, "save_panel", lambda config: saved.update(config))
    token = main.make_csrf_token()

    response = client().post(
        "/settings",
        data={
            "base_url": "https://panel.example.net/admin",
            "api_path": "/panel/api",
            "api_token": "panel-api-token",
            "csrf_token": token,
        },
        auth=("tester", "admin-password"),
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/settings?message=%D0%9D%D0%B0%D1%81%D1%82%D1%80%D0%BE%D0%B9%D0%BA%D0%B8%20%D1%81%D0%BE%D1%85%D1%80%D0%B0%D0%BD%D0%B5%D0%BD%D1%8B"
    assert saved == {
        "base_url": "https://panel.example.net/admin/",
        "api_path": "/panel/api",
        "api_token": "panel-api-token",
    }


def test_settings_keeps_saved_token_when_token_field_is_blank(monkeypatch):
    auth_env(monkeypatch)
    saved = {}
    monkeypatch.setattr(main, "get_panel", lambda: {
        "base_url": "https://old.example.net/", "api_path": "/old/api", "api_token": "saved-token"
    })
    monkeypatch.setattr(main, "save_panel", lambda config: saved.update(config))
    response = client().post(
        "/settings",
        data={
            "base_url": "https://new.example.net",
            "api_path": "/panel/api",
            "api_token": "",
            "csrf_token": main.make_csrf_token(),
        },
        auth=("tester", "admin-password"),
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings?message=%D0%9D%D0%B0%D1%81%D1%82%D1%80%D0%BE%D0%B9%D0%BA%D0%B8%20%D1%81%D0%BE%D1%85%D1%80%D0%B0%D0%BD%D0%B5%D0%BD%D1%8B"
    assert saved["api_token"] == "saved-token"
    assert saved["base_url"] == "https://new.example.net/"


def test_settings_requires_api_token_on_first_configuration(monkeypatch):
    auth_env(monkeypatch)
    monkeypatch.setattr(main, "get_panel", lambda: None)
    monkeypatch.setattr(main, "save_panel", lambda config: pytest.fail("settings were saved"))
    response = client().post(
        "/settings",
        data={
            "base_url": "https://panel.example.net/",
            "api_path": "/panel/api",
            "api_token": "",
            "csrf_token": main.make_csrf_token(),
        },
        auth=("tester", "admin-password"),
    )
    assert response.status_code == 400
    assert "API Token" in response.text


@pytest.mark.parametrize("base_url,api_path", [
    ("not-a-url", "/panel/api"),
    ("ftp://panel.example.net/", "/panel/api"),
    ("https://panel.example.net/", "https://other.example.net/api"),
    ("https://panel.example.net/", "/panel/../admin"),
])
def test_settings_rejects_invalid_panel_address_or_api_path(monkeypatch, base_url, api_path):
    auth_env(monkeypatch)
    monkeypatch.setattr(main, "save_panel", lambda config: pytest.fail("settings were saved"))
    response = client().post(
        "/settings",
        data={
            "base_url": base_url,
            "api_path": api_path,
            "api_token": "panel-api-token",
            "csrf_token": main.make_csrf_token(),
        },
        auth=("tester", "admin-password"),
    )
    assert response.status_code == 400


def test_settings_rejects_missing_or_invalid_csrf_token(monkeypatch):
    auth_env(monkeypatch)
    response = client().post(
        "/settings",
        data={
            "base_url": "https://panel.example.net/",
            "api_path": "/panel/api",
            "api_token": "panel-api-token",
            "csrf_token": "invalid",
        },
        auth=("tester", "admin-password"),
    )
    assert response.status_code == 403


def test_csrf_token_expiration_and_future_skew_are_enforced(monkeypatch):
    auth_env(monkeypatch)
    monkeypatch.setattr(main.time, "time", lambda: 10_000)

    for token in ("1.invalid", "10061.invalid"):
        try:
            main.verify_csrf(token)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 403
            assert "expired" in exc.detail.lower()
        else:
            raise AssertionError(f"Expired/future CSRF token was accepted: {token}")


def test_generate_rejects_duplicate_client_emails(monkeypatch):
    auth_env(monkeypatch)
    monkeypatch.setattr(main, "verify_csrf", lambda token: None)
    monkeypatch.setattr(main, "panel_data", lambda: (
        {}, [
            {"email": "duplicate", "sub_id": "sub-1", "enabled": True},
            {"email": "duplicate", "sub_id": "sub-2", "enabled": True},
        ], {}
    ))
    response = client().post(
        "/generate",
        data={"client_email": "duplicate", "interval": "3600", "csrf_token": "test-token"},
        auth=("tester", "admin-password"),
    )
    assert response.status_code == 400
    assert "не уникален" in response.text


def test_generate_rejects_interval_outside_supported_range(monkeypatch, tmp_path):
    auth_env(monkeypatch)
    template_path = tmp_path / "template.yaml"
    template_path.write_text(
        "  __DERIVED_PROVIDER_NAME__\n"
        '  "__CLIENT_SUBSCRIPTION_URL__"\n'
        "  __SUBSCRIPTION_UPDATE_INTERVAL__\n"
        "  __DERIVED_PROVIDER_NAME__\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(main, "TEMPLATE_PATH", template_path)
    monkeypatch.setattr(main, "verify_csrf", lambda token: None)
    monkeypatch.setattr(main, "panel_data", lambda: (
        {}, [{"email": "selected", "sub_id": "sub-1", "enabled": True}], {}
    ))
    monkeypatch.setattr(
        main.ThreeXUI,
        "subscription_url",
        staticmethod(lambda config, settings, sub_id: "https://assets.example.net/sub/" + sub_id),
    )

    response = client().post(
        "/generate",
        data={"client_email": "selected", "interval": "30", "template_name": "template.yaml", "csrf_token": "test-token"},
        auth=("tester", "admin-password"),
    )
    assert response.status_code == 400
    assert "interval" in response.text.lower()


def test_generate_reports_missing_template(monkeypatch, tmp_path):
    auth_env(monkeypatch)
    monkeypatch.setattr(main, "TEMPLATE_PATH", tmp_path / "does-not-exist.yaml")
    monkeypatch.setattr(main, "verify_csrf", lambda token: None)
    monkeypatch.setattr(main, "panel_data", lambda: (
        {}, [{"email": "selected", "sub_id": "sub-1", "enabled": True}], {}
    ))
    response = client().post(
        "/generate",
        data={"client_email": "selected", "interval": "3600", "csrf_token": "test-token"},
        auth=("tester", "admin-password"),
    )
    assert response.status_code == 500
    assert "шаблон" in response.text.lower()


def test_health_endpoint_is_public_and_returns_ok():
    response = client().get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}



def test_login_rejects_wrong_credentials_without_creating_session(monkeypatch):
    auth_env(monkeypatch)
    test_client = TestClient(main.app, follow_redirects=False)
    response = test_client.post(
        "/login",
        data={
            "username": "tester",
            "password": "wrong-password",
            "csrf_token": main.make_csrf_token(),
            "next": "/",
        },
    )
    assert response.status_code == 401
    assert "Неверный логин или пароль" in response.text
    assert main.SESSION_COOKIE not in test_client.cookies


def test_login_sets_http_only_session_and_logout_clears_it(monkeypatch):
    auth_env(monkeypatch)
    test_client = TestClient(main.app, follow_redirects=False)
    response = test_client.post(
        "/login",
        data={
            "username": "tester",
            "password": "admin-password",
            "csrf_token": main.make_csrf_token(),
            "next": "/",
        },
    )
    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    assert "httponly" in cookie.lower()
    assert "samesite=lax" in cookie.lower()
    assert main._session_username(test_client.cookies.get(main.SESSION_COOKIE)) == "tester"

    logout = test_client.post(
        "/logout",
        data={"csrf_token": main.make_csrf_token()},
    )
    assert logout.status_code == 303
    assert logout.headers["location"] == "/login"
    assert main._session_username(test_client.cookies.get(main.SESSION_COOKIE)) is None


def test_login_rejects_external_redirect_target(monkeypatch):
    auth_env(monkeypatch)
    test_client = TestClient(main.app, follow_redirects=False)
    response = test_client.post(
        "/login",
        data={
            "username": "tester",
            "password": "admin-password",
            "csrf_token": main.make_csrf_token(),
            "next": "//evil.example/",
        },
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_subscription_url_endpoint_returns_only_selected_enabled_client_url(monkeypatch):
    auth_env(monkeypatch)
    monkeypatch.setattr(main, "verify_csrf", lambda token: None)
    monkeypatch.setattr(main, "panel_data", lambda: (
        {"base_url": "https://panel.example.net/"},
        [
            {"email": "selected", "sub_id": "sub-123", "enabled": True},
            {"email": "disabled", "sub_id": "sub-456", "enabled": False},
        ],
        {"subEnable": True, "subClashEnable": False},
    ))
    monkeypatch.setattr(
        main.ThreeXUI,
        "standard_subscription_url",
        staticmethod(lambda config, settings, sub_id: "https://assets.example.net/sub/" + sub_id),
    )

    response = client().post(
        "/subscription-url",
        data={"client_email": "selected", "csrf_token": "test-token"},
    )
    assert response.status_code == 200
    assert response.json() == {"url": "https://assets.example.net/sub/sub-123"}
    assert response.headers["cache-control"] == "no-store"


def test_generate_rejects_template_path_instead_of_catalog_name(monkeypatch):
    auth_env(monkeypatch)
    monkeypatch.setattr(main, "verify_csrf", lambda token: None)
    monkeypatch.setattr(main, "panel_data", lambda: (
        {}, [{"email": "selected", "sub_id": "sub-1", "enabled": True}], {}
    ))
    monkeypatch.setattr(
        main.ThreeXUI,
        "subscription_url",
        staticmethod(lambda config, settings, sub_id: "https://assets.example.net/sub/" + sub_id),
    )
    response = client().post(
        "/generate",
        data={
            "client_email": "selected",
            "interval": "3600",
            "template_name": "../../etc/passwd",
            "csrf_token": "test-token",
        },
    )
    assert response.status_code == 400
    assert "неизвестный YAML-шаблон" in response.text
