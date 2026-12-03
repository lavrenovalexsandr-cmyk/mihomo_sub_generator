from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .generator import GenerationError, provider_name, render_template
from .panel import PanelError, ThreeXUI
from .storage import get_panel, save_panel

app = FastAPI(title="Mihomo Subscription Generator")
APP_DIR = Path(__file__).resolve().parent
TEMPLATE_PATH = Path(os.getenv("APP_TEMPLATE_PATH", "templates/by_Lavrenov.yaml"))
OUTPUT_DIR = Path(os.getenv("APP_OUTPUT_DIR", "data/generated"))
SESSION_COOKIE = "mihomo_session"
SESSION_TTL = 12 * 60 * 60

templates = Jinja2Templates(directory=str(APP_DIR / "templates"))
app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")


def _admin_credentials() -> tuple[str, str]:
    return os.getenv("APP_ADMIN_USERNAME", ""), os.getenv("APP_ADMIN_PASSWORD", "")


def _signing_secret() -> bytes:
    secret = (
        os.getenv("APP_SESSION_SECRET")
        or os.getenv("APP_CSRF_SECRET")
        or os.getenv("APP_ADMIN_PASSWORD", "")
    )
    return secret.encode("utf-8")


def make_csrf_token() -> str:
    timestamp = str(int(time.time()))
    username, _ = _admin_credentials()
    secret = os.getenv("APP_CSRF_SECRET") or os.getenv("APP_ADMIN_PASSWORD", "")
    message = f"{username}:{timestamp}".encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return f"{timestamp}.{signature}"


def verify_csrf(token: str) -> None:
    try:
        timestamp_text, supplied = token.split(".", 1)
        timestamp = int(timestamp_text)
    except (ValueError, AttributeError) as exc:
        raise HTTPException(403, "Invalid form token") from exc
    now = int(time.time())
    if timestamp > now + 60 or now - timestamp > 3600:
        raise HTTPException(403, "Form token expired; reload the page")
    username, _ = _admin_credentials()
    secret = os.getenv("APP_CSRF_SECRET") or os.getenv("APP_ADMIN_PASSWORD", "")
    message = f"{username}:{timestamp_text}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(403, "Invalid form token")


def _session_cookie_value(username: str) -> str:
    payload = json.dumps(
        {"username": username, "issued": int(time.time()), "nonce": secrets.token_urlsafe(16)},
        separators=(",", ":"),
    ).encode("utf-8")
    encoded = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    signature = hmac.new(_signing_secret(), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}"


def _session_username(value: str | None) -> str | None:
    if not value or not _signing_secret():
        return None
    try:
        encoded, supplied = value.split(".", 1)
        expected = hmac.new(_signing_secret(), encoded.encode("ascii"), hashlib.sha256).hexdigest()
        if not secrets.compare_digest(supplied, expected):
            return None
        payload = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        session = json.loads(payload)
        username = session["username"]
        issued = int(session["issued"])
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None
    now = int(time.time())
    expected_username, _ = _admin_credentials()
    if not expected_username or username != expected_username:
        return None
    if issued > now + 60 or now - issued > SESSION_TTL:
        return None
    return username


def require_admin(request: Request) -> str:
    username, password = _admin_credentials()
    if not username or not password:
        raise HTTPException(status_code=503, detail="Admin credentials are not configured")
    authenticated = _session_username(request.cookies.get(SESSION_COOKIE))
    if authenticated is None:
        raise HTTPException(
            status_code=303,
            detail="Authentication required",
            headers={"Location": "/login"},
        )
    return authenticated


def _safe_next(value: str | None) -> str:
    if value and value.startswith("/") and not value.startswith("//") and not urlsplit(value).netloc:
        return value
    return "/"


def _render(request: Request, name: str, **context) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name=name,
        context={"request": request, **context},
    )


def panel_data():
    config = get_panel()
    if not config:
        raise HTTPException(400, "Сначала настройте подключение к 3x-ui")
    panel = ThreeXUI(config)
    try:
        clients, settings = panel.load_data()
        return config, clients, settings
    except PanelError as exc:
        raise HTTPException(502, str(exc)) from exc
    finally:
        panel.close()


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/"):
    username, password = _admin_credentials()
    if not username or not password:
        raise HTTPException(status_code=503, detail="Admin credentials are not configured")
    if _session_username(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse("/", status_code=303)
    return _render(request, "login.html", csrf_token=make_csrf_token(), next_url=_safe_next(next), error=None)


@app.post("/login", response_class=HTMLResponse)
def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(...),
    next: str = Form("/"),
):
    configured_user, configured_password = _admin_credentials()
    if not configured_user or not configured_password:
        raise HTTPException(status_code=503, detail="Admin credentials are not configured")
    verify_csrf(csrf_token)
    valid = secrets.compare_digest(username, configured_user) and secrets.compare_digest(
        password, configured_password
    )
    if not valid:
        return _render(
            request, "login.html", csrf_token=make_csrf_token(),
            next_url=_safe_next(next), error="Неверный логин или пароль",
        ).__class__(
            content=templates.get_template("login.html").render(
                request=request, csrf_token=make_csrf_token(),
                next_url=_safe_next(next), error="Неверный логин или пароль",
            ),
            status_code=401,
        )
    response = RedirectResponse(_safe_next(next), status_code=303)
    response.set_cookie(
        key=SESSION_COOKIE,
        value=_session_cookie_value(configured_user),
        max_age=SESSION_TTL,
        httponly=True,
        secure=os.getenv("APP_COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes"},
        samesite="lax",
        path="/",
    )
    return response


@app.post("/logout")
def logout(_: str = Depends(require_admin), csrf_token: str = Form(...)):
    verify_csrf(csrf_token)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@app.get("/", response_class=HTMLResponse)
def home(request: Request, _: str = Depends(require_admin), message: str | None = None):
    config = get_panel()
    return _render(
        request, "home.html", config=config,
        configured=bool(config and config.get("api_token")),
        csrf_token=make_csrf_token(), message=message,
    )


@app.post("/settings", response_class=HTMLResponse)
def settings(
    request: Request,
    base_url: str = Form(...), api_path: str = Form(...),
    api_token: str = Form(""), csrf_token: str = Form(...),
    _: str = Depends(require_admin),
):
    verify_csrf(csrf_token)
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(400, "Некорректный URL панели")
    if not api_path.startswith("/") or "://" in api_path or ".." in api_path:
        raise HTTPException(400, "Некорректный API path")
    existing = get_panel()
    token = api_token.strip() or (existing.get("api_token", "") if existing else "")
    if not token:
        raise HTTPException(400, "Укажите API Token 3x-ui")
    save_panel({
        "base_url": base_url.rstrip("/") + "/",
        "api_path": api_path,
        "api_token": token,
    })
    config = get_panel()
    return _render(
        request, "home.html", config=config, configured=bool(config and config.get("api_token")),
        csrf_token=make_csrf_token(), message="Настройки сохранены.",
    )


@app.get("/clients", response_class=HTMLResponse)
def clients(request: Request, _: str = Depends(require_admin)):
    _, entries, settings = panel_data()
    eligible = [item for item in entries if item["enabled"] and item["sub_id"]]
    if not eligible:
        raise HTTPException(400, "Не найдено включённых клиентов с subId")
    clash_enabled = str(settings.get("subClashEnable")).lower() in {"true", "1"}
    return _render(
        request, "clients.html",
        total_clients=len(entries), eligible=eligible,
        clash_path=str(settings.get("subClashPath") or "не задан"),
        clash_state="включена" if clash_enabled else "выключена",
        csrf_token=make_csrf_token(),
    )


@app.post("/generate")
def generate(
    client_email: str = Form(...), interval: int = Form(3600), csrf_token: str = Form(...),
    _: str = Depends(require_admin),
):
    verify_csrf(csrf_token)
    config, entries, settings = panel_data()
    matches = [item for item in entries if item["email"] == client_email]
    if len(matches) != 1:
        raise HTTPException(400, "Клиент не найден или email не уникален; обновите список клиентов")
    client = matches[0]
    if not client["enabled"] or not client["sub_id"]:
        raise HTTPException(400, "Клиент отключён или не имеет subId")
    if not TEMPLATE_PATH.is_file():
        raise HTTPException(500, "Файл YAML-шаблона не найден")
    try:
        subscription = ThreeXUI.subscription_url(config, settings, client["sub_id"])
        template = TEMPLATE_PATH.read_text(encoding="utf-8")
        output = render_template(template, subscription, interval)
    except (PanelError, GenerationError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc

    name = provider_name(subscription)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(OUTPUT_DIR, 0o700)
    except OSError:
        pass
    target = OUTPUT_DIR / f"{name}.yaml"
    target.write_text(output, encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return FileResponse(
        target,
        media_type="application/yaml",
        filename=f"mihomo-{name}.yaml",
    )


@app.get("/health")
def health():
    return {"status": "ok"}
