from fastapi.testclient import TestClient

from app import main


def test_app_path_helpers_keep_navigation_inside_random_prefix(monkeypatch):
    monkeypatch.setattr(main, "APP_BASE_PATH", "/mshg-random-secret-segment-123456")
    assert main._app_path("/login") == "/mshg-random-secret-segment-123456/login"
    assert main._safe_next("/mshg-random-secret-segment-123456/clients") == (
        "/mshg-random-secret-segment-123456/clients"
    )
    assert main._safe_next("/login") == "/mshg-random-secret-segment-123456/"
    assert main._safe_next("//attacker.example/") == "/mshg-random-secret-segment-123456/"


def test_login_template_uses_configured_random_prefix(monkeypatch):
    monkeypatch.setattr(main, "APP_BASE_PATH", "/mshg-random-secret-segment-123456")
    monkeypatch.setenv("APP_ADMIN_USERNAME", "tester")
    monkeypatch.setenv("APP_ADMIN_PASSWORD", "test-password")

    response = TestClient(main.app).get("/login")

    assert response.status_code == 200
    assert 'action="/mshg-random-secret-segment-123456/login"' in response.text
    assert 'href="/mshg-random-secret-segment-123456/static/css/app.css"' in response.text
    assert 'name="next" value="/mshg-random-secret-segment-123456/"' in response.text
