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
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .generator import GenerationError, provider_name, render_template
from .panel import PanelError, ThreeXUI
from .storage import get_panel, save_panel

def _configured_base_path() -> str:
    value = os.getenv("APP_BASE_PATH", "").strip()
    if not value or value == "/":
        return ""
    if (
        not value.startswith("/")
        or value.endswith("/")
        or "//" in value
        or "?" in value
        or "#" in value
        or ".." in value.split("/")
        or any(char in value for char in ("\\x00", "\\r", "\\n", "\\\\"))
    ):
        raise RuntimeError("APP_BASE_PATH is invalid")
    return value


APP_BASE_PATH = _configured_base_path()


def _app_path(path: str) -> str:
    if not path.startswith("/"):
        raise ValueError("Application path must be absolute")
    return f"{APP_BASE_PATH}{path}" if APP_BASE_PATH else path


app = FastAPI(title="Mihomo Subscription Generator", root_path=APP_BASE_PATH)
APP_DIR = Path(__file__).resolve().parent
TEMPLATE_PATH = Path(os.getenv("APP_TEMPLATE_PATH", "templates/by_Lavrenov.yaml"))
TEMPLATE_DIR = APP_DIR.parent / "templates"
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
            headers={"Location": _app_path("/login")},
        )
    return authenticated


def _safe_next(value: str | None) -> str:
    fallback = _app_path("/")
    if not value or not value.startswith("/") or value.startswith("//") or urlsplit(value).netloc:
        return fallback
    if APP_BASE_PATH and value not in {APP_BASE_PATH, APP_BASE_PATH + "/"} and not value.startswith(APP_BASE_PATH + "/"):
        return fallback
    return value


def _render(request: Request, name: str, **context) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name=name,
        context={"request": request, "base_path": APP_BASE_PATH, **context},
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
def login_page(request: Request, next: str | None = None):
    username, password = _admin_credentials()
    if not username or not password:
        raise HTTPException(status_code=503, detail="Admin credentials are not configured")
    if _session_username(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse(_app_path("/"), status_code=303)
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
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "request": request,
                "base_path": APP_BASE_PATH,
                "csrf_token": make_csrf_token(),
                "next_url": _safe_next(next),
                "error": "Неверный логин или пароль",
            },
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
        path=(_app_path("/") if APP_BASE_PATH else "/"),
    )
    return response


@app.post("/logout")
def logout(_: str = Depends(require_admin), csrf_token: str = Form(...)):
    verify_csrf(csrf_token)
    response = RedirectResponse(_app_path("/login"), status_code=303)
    response.delete_cookie(SESSION_COOKIE, path=(_app_path("/") if APP_BASE_PATH else "/"))
    return response


@app.get("/")
def home():
    # The public domain root must never disclose or redirect to APP_BASE_PATH.
    return Response(
        content="Not found\\n",
        status_code=404,
        media_type="text/plain",
        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"},
    )


@app.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    _: str = Depends(require_admin),
    message: str | None = None,
):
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
    return RedirectResponse(_app_path("/settings") + "?message=Настройки%20сохранены", status_code=303)


def _template_catalog() -> dict[str, Path]:
    catalog: dict[str, Path] = {}
    if TEMPLATE_DIR.is_dir():
        for path in sorted(TEMPLATE_DIR.iterdir(), key=lambda item: item.name.lower()):
            if path.is_file() and not path.is_symlink() and path.suffix.lower() in {".yaml", ".yml"}:
                catalog[path.name] = path
    configured_path = TEMPLATE_PATH
    if not configured_path.is_absolute():
        configured_path = Path.cwd() / configured_path
    catalog.setdefault(configured_path.name, configured_path)
    return catalog


@app.get("/clients", response_class=HTMLResponse)
def clients(request: Request, _: str = Depends(require_admin)):
    template_catalog = _template_catalog()
    template_options = [
        {"value": name, "label": Path(name).stem}
        for name in template_catalog
    ]
    selected_template = TEMPLATE_PATH.name
    try:
        _, entries, settings = panel_data()
    except HTTPException as exc:
        if exc.status_code != 400 or exc.detail != "Сначала настройте подключение к 3x-ui":
            raise
        return _render(
            request, "clients.html",
            total_clients=0, eligible=[], clash_path="не задан",
            clash_state="не настроена", csrf_token=make_csrf_token(),
            template_options=template_options, selected_template=selected_template,
            configuration_missing=True,
        )
    eligible = [item for item in entries if item["enabled"] and item["sub_id"]]
    clash_enabled = str(settings.get("subClashEnable")).lower() in {"true", "1"}
    return _render(
        request, "clients.html",
        total_clients=len(entries), eligible=eligible,
        clash_path=str(settings.get("subClashPath") or "не задан"),
        clash_state="включена" if clash_enabled else "выключена",
        csrf_token=make_csrf_token(),
        template_options=template_options, selected_template=selected_template,
        configuration_missing=False,
    )


def _selected_client(client_email: str) -> tuple[dict, dict, dict]:
    config, entries, settings = panel_data()
    matches = [item for item in entries if item["email"] == client_email]
    if len(matches) != 1:
        raise HTTPException(400, "Клиент не найден или email не уникален; обновите список клиентов")
    client = matches[0]
    if not client["enabled"] or not client["sub_id"]:
        raise HTTPException(400, "Клиент отключён или не имеет subId")
    return config, client, settings


@app.post("/subscription-url")
def subscription_url(
    client_email: str = Form(...),
    csrf_token: str = Form(...),
    _: str = Depends(require_admin),
):
    verify_csrf(csrf_token)
    config, client, settings = _selected_client(client_email)
    try:
        subscription = ThreeXUI.standard_subscription_url(config, settings, client["sub_id"])
    except PanelError as exc:
        raise HTTPException(400, str(exc)) from exc
    return JSONResponse(
        {"url": subscription},
        headers={"Cache-Control": "no-store"},
    )


@app.post("/generate")
def generate(
    client_email: str = Form(...),
    interval: int = Form(3600),
    template_name: str = Form(""),
    csrf_token: str = Form(...),
    _: str = Depends(require_admin),
):
    verify_csrf(csrf_token)
    template_catalog = _template_catalog()
    selected_name = template_name or TEMPLATE_PATH.name
    template_path = template_catalog.get(selected_name)
    if template_path is None:
        raise HTTPException(400, "Выбран неизвестный YAML-шаблон")
    if not template_path.is_file():
        raise HTTPException(500, "Файл YAML-шаблона не найден")
    config, client, settings = _selected_client(client_email)
    try:
        subscription = ThreeXUI.subscription_url(config, settings, client["sub_id"])
        template = template_path.read_text(encoding="utf-8")
        output = render_template(template, subscription, interval)
    except PanelError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (GenerationError, OSError) as exc:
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


@app.get("/_internal/subscription/mihomo/{sub_id}")
def public_mihomo_subscription(sub_id: str, request: Request):
    """Serve the shared subscription's Mihomo response to the local Nginx proxy only."""
    expected_token = os.getenv("APP_INTERNAL_SUBSCRIPTION_SECRET", "")
    supplied_token = request.headers.get("X-Generator-Internal-Token", "")
    if not expected_token or not secrets.compare_digest(supplied_token, expected_token):
        # Do not reveal whether this internal-only endpoint exists.
        raise HTTPException(404, "Not found")

    if not sub_id or len(sub_id) > 512 or any(char in sub_id for char in ("/", "\\x00", "\\r", "\\n")):
        raise HTTPException(404, "Subscription unavailable")

    try:
        config, entries, settings = panel_data()
        matches = [item for item in entries if item["sub_id"] == sub_id]
        if len(matches) != 1 or not matches[0]["enabled"]:
            raise HTTPException(404, "Subscription unavailable")

        subscription = ThreeXUI.subscription_url(config, settings, sub_id)
        standard_subscription = ThreeXUI.standard_subscription_url(config, settings, sub_id)
        ThreeXUI.validate_non_recursive_subscription_url(
            config, settings, subscription, standard_subscription
        )
        template_path = TEMPLATE_PATH
        if not template_path.is_absolute():
            template_path = Path.cwd() / template_path
        if not template_path.is_file():
            raise HTTPException(503, "Subscription template is unavailable")

        try:
            interval = int(os.getenv("APP_PUBLIC_SUBSCRIPTION_INTERVAL", "3600"))
        except ValueError as exc:
            raise HTTPException(503, "Subscription service is not configured") from exc

        template = template_path.read_text(encoding="utf-8")
        output = render_template(template, subscription, interval)
    except HTTPException:
        raise
    except (PanelError, GenerationError, OSError, ValueError) as exc:
        # Keep panel errors, subscription identifiers, and filesystem details out
        # of public responses. Detailed diagnostics belong in protected admin logs.
        raise HTTPException(503, "Subscription temporarily unavailable") from exc

    return Response(
        content=output,
        media_type="application/yaml",
        headers={
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/health")
def health():
    return {"status": "ok"}
