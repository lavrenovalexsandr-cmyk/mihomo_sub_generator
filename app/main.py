from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Response, status
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
import secrets

from .generator import GenerationError, render_template
from .panel import PanelError, ThreeXUI
from .storage import get_panel, save_panel

app = FastAPI(title="Mihomo Subscription Generator")
security = HTTPBasic()
TEMPLATE_PATH = Path(os.getenv("APP_TEMPLATE_PATH", "templates/by_Lavrenov.yaml"))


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
    alert = f'<p class="notice">{message}</p>' if message else ""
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


@app.get("/", response_class=HTMLResponse)
def home(_: str = Depends(require_admin)):
    config = get_panel()
    configured = config is not None
    body = f"""
<p>Генерация выполняется заменой только трёх разрешённых маркеров. Остальной текст шаблона не меняется.</p>
<h2>Подключение к 3x-ui</h2>
<form method="post" action="/settings">
<label>Базовый URL панели</label><input name="base_url" type="url" required placeholder="https://panel.example.com/basePath" value="{config['base_url'] if configured else ''}">
<label>API path</label><input name="api_path" required value="{config['api_path'] if configured else '/panel/api'}">
<label>Логин</label><input name="username" required value="{config['username'] if configured else ''}">
<label>Пароль</label><input name="password" type="password" required autocomplete="new-password" placeholder="Пароль панели">
<label>Путь подписки (subClashPath / subPath)</label><input name="subscription_path" required value="{config['subscription_path'] if configured else ''}" placeholder="например, /sub/">
<small>Пока задаётся явно. Автоматическое чтение настроек подписки из API добавим после проверки точного endpoint вашей версии 3x-ui.</small><br>
<button type="submit">Сохранить настройки</button></form>
"""
    if configured:
        body += """
<h2>Клиенты</h2><form method="get" action="/clients"><button type="submit">Получить список клиентов</button></form>
<p><small>Подключение к панели выполняет только авторизацию и GET-запросы чтения.</small></p>
"""
    return page(body)


@app.post("/settings", response_class=HTMLResponse)
def settings(
    base_url: str = Form(...), api_path: str = Form(...), username: str = Form(...),
    password: str = Form(...), subscription_path: str = Form(""),
    _: str = Depends(require_admin),
):
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(400, "Invalid panel URL")
    if not api_path.startswith("/") or "://" in api_path:
        raise HTTPException(400, "API path must be a relative path beginning with /")
    save_panel({
        "base_url": base_url.rstrip("/") + "/",
        "api_path": api_path,
        "username": username,
        "password": password,
        "subscription_path": subscription_path.strip("/"),
    })
    return page('<p>Настройки сохранены.</p><p><a href="/">Вернуться</a></p>')


@app.get("/clients", response_class=HTMLResponse)
def clients(_: str = Depends(require_admin)):
    config = get_panel()
    if not config:
        raise HTTPException(400, "Configure the 3x-ui panel first")
    panel = ThreeXUI(config)
    try:
        entries = panel.clients()
    except PanelError as exc:
        raise HTTPException(502, str(exc)) from exc
    finally:
        panel.close()
    rows = "".join(
        f'<option value="{i}">{item["email"]}{" (disabled)" if not item["enabled"] else ""}</option>'
        for i, item in enumerate(entries)
    )
    # Do not place subIds into HTML. This route is currently a connection smoke test;
    # selection/generation is wired after subscription path semantics are verified.
    return page(f'<p>Получено клиентов: {len(entries)}</p><ul>{rows.replace("<option", "<li").replace("</option>", "</li>")}</ul><p><a href="/">Назад</a></p>')


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/generate")
def generate(_: str = Depends(require_admin)):
    raise HTTPException(501, "Client selection and subscription URL resolution are the next implementation step")
