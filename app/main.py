from __future__ import annotations

import html
import hmac
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, status
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from .generator import GenerationError, provider_name, render_template
from .panel import PanelError, ThreeXUI
from .storage import get_panel, save_panel

app = FastAPI(title="Mihomo Subscription Generator")
security = HTTPBasic()
TEMPLATE_PATH = Path(os.getenv("APP_TEMPLATE_PATH", "templates/by_Lavrenov.yaml"))
OUTPUT_DIR = Path(os.getenv("APP_OUTPUT_DIR", "data/generated"))


def make_csrf_token() -> str:
    timestamp = str(int(time.time()))
    username = os.getenv("APP_ADMIN_USERNAME", "")
    secret = os.getenv("APP_CSRF_SECRET") or os.getenv("APP_ADMIN_PASSWORD", "")
    message = f"{username}:{timestamp}".encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"), message, "sha256").hexdigest()
    return f"{timestamp}.{signature}"


def csrf_field() -> str:
    return f'<input type="hidden" name="csrf_token" value="{make_csrf_token()}">'


def verify_csrf(token: str) -> None:
    try:
        timestamp_text, supplied = token.split(".", 1)
        timestamp = int(timestamp_text)
    except (ValueError, AttributeError) as exc:
        raise HTTPException(403, "Invalid form token") from exc
    now = int(time.time())
    if timestamp > now + 60 or now - timestamp > 3600:
        raise HTTPException(403, "Form token expired; reload the page")
    username = os.getenv("APP_ADMIN_USERNAME", "")
    secret = os.getenv("APP_CSRF_SECRET") or os.getenv("APP_ADMIN_PASSWORD", "")
    message = f"{username}:{timestamp_text}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), message, "sha256").hexdigest()
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(403, "Invalid form token")


def require_admin(credentials: HTTPBasicCredentials = Depends(security)):
    expected_user = os.getenv("APP_ADMIN_USERNAME", "")
    expected_password = os.getenv("APP_ADMIN_PASSWORD", "")
    if not expected_user or not expected_password:
        raise HTTPException(status_code=503, detail="Admin credentials are not configured")
    valid = secrets.compare_digest(credentials.username, expected_user) and secrets.compare_digest(
        credentials.password, expected_password
    )
    if not valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


def page(body: str, message: str = "") -> str:
    alert = f'<p class="notice">{html.escape(message)}</p>' if message else ""
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mihomo Subscription Generator</title>
<style>
body{{font:16px system-ui,sans-serif;max-width:780px;margin:40px auto;padding:0 18px;background:#f5f7fb;color:#182235}}
main{{background:white;padding:28px;border:1px solid #dce3ee;border-radius:12px}}
label{{display:block;margin:16px 0 6px;font-weight:600}}input,select{{box-sizing:border-box;width:100%;padding:10px;border:1px solid #b9c5d5;border-radius:6px}}
button{{margin-top:20px;padding:10px 16px;border:0;border-radius:6px;background:#1769aa;color:white;cursor:pointer}}
.notice{{padding:10px;background:#eef5ff;border-radius:6px}}small{{color:#526174}}
</style></head><body><main><h1>Mihomo Subscription Generator</h1>{alert}{body}</main></body></html>"""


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


@app.get("/", response_class=HTMLResponse)
def home(_: str = Depends(require_admin)):
    config = get_panel()
    has_config = config is not None
    configured = bool(config and config.get("api_token"))
    body = f"""
<p>Генератор заменяет только три разрешённых маркера. Остальной текст шаблона не меняется.</p>
<h2>Подключение к 3x-ui</h2>
<form method="post" action="/settings">
{csrf_field()}
<label>Базовый URL панели</label><input name="base_url" type="url" required placeholder="https://panel.example.com/basePath" value="{html.escape(config['base_url']) if has_config else ''}">
<label>API path</label><input name="api_path" required value="{html.escape(config['api_path']) if has_config else '/panel/api'}">
<label>API Token 3x-ui</label><input name="api_token" type="password" autocomplete="new-password" placeholder="Введите API Token">
<small>Токен хранится в зашифрованном виде. Если он уже сохранён, оставьте поле пустым.</small>
<button type="submit">Сохранить настройки</button></form>
"""
    if configured:
        body += '<h2>Генерация</h2><form method="get" action="/clients"><button type="submit">Загрузить клиентов из 3x-ui</button></form>'
    return page(body)


@app.post("/settings", response_class=HTMLResponse)
def settings(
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
    return page('<p>Настройки сохранены.</p><p><a href="/">Вернуться</a></p>')


@app.get("/clients", response_class=HTMLResponse)
def clients(_: str = Depends(require_admin)):
    _, entries, settings = panel_data()
    eligible = [item for item in entries if item["enabled"] and item["sub_id"]]
    if not eligible:
        return page('<p>Не найдено включённых клиентов с subId.</p><p><a href="/">Назад</a></p>')
    options = "".join(
        f'<option value="{html.escape(item["email"], quote=True)}">{html.escape(item["email"])}</option>'
        for item in eligible
    )
    path = html.escape(str(settings.get("subClashPath") or "не задан"))
    clash_enabled = str(settings.get("subClashEnable")).lower() in {"true", "1"}
    state = "включена" if clash_enabled else "выключена"
    body = f"""
<p>Получено клиентов: {len(entries)}. Доступных для генерации: {len(eligible)}.</p>
<p>Clash/Mihomo-подписка в панели: <b>{state}</b>; путь: <code>{path}</code>.</p>
<form method="post" action="/generate">
{csrf_field()}
<label>Клиент</label><select name="client_email" required>{options}</select>
<label>Интервал обновления подписки (секунды)</label><input name="interval" type="number" min="60" max="604800" step="60" value="3600" required>
<button type="submit">Сгенерировать и скачать YAML</button></form>
<p><a href="/">Назад к настройкам</a></p>
"""
    return page(body)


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
