"""Read-only 3x-ui API adapter."""
from __future__ import annotations

from urllib.parse import urljoin

import httpx


class PanelError(RuntimeError):
    pass


class ThreeXUI:
    def __init__(self, config: dict, timeout: float = 15.0):
        self.base_url = config["base_url"].rstrip("/") + "/"
        self.api_path = "/" + config["api_path"].strip("/") + "/"
        self.username = config["username"]
        self.password = config["password"]
        self.client = httpx.Client(timeout=timeout, follow_redirects=True)

    def close(self):
        self.client.close()

    def login(self):
        response = self.client.post(
            urljoin(self.base_url, "login"),
            data={"username": self.username, "password": self.password},
        )
        if response.status_code >= 400:
            raise PanelError(f"3x-ui login failed (HTTP {response.status_code})")
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if isinstance(payload, dict) and payload.get("success") is False:
            raise PanelError("3x-ui rejected the login credentials")

    def _get(self, endpoint: str):
        response = self.client.get(urljoin(self.base_url, self.api_path.lstrip("/") + endpoint.lstrip("/")))
        if response.status_code >= 400:
            raise PanelError(f"3x-ui API request failed (HTTP {response.status_code})")
        try:
            payload = response.json()
        except ValueError as exc:
            raise PanelError("3x-ui returned an invalid JSON response") from exc
        if isinstance(payload, dict) and payload.get("success") is False:
            raise PanelError("3x-ui API returned an unsuccessful response")
        return payload.get("obj") if isinstance(payload, dict) and "obj" in payload else payload

    def clients(self) -> list[dict]:
        self.login()
        payload = self._get("clients/list")
        if isinstance(payload, dict) and isinstance(payload.get("clients"), list):
            payload = payload["clients"]
        if not isinstance(payload, list):
            raise PanelError("Unexpected 3x-ui clients response format")
        # Only expose fields needed by the UI. Never return credentials or IDs other than the
        # opaque subscription identifier required later by the URL builder.
        result = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            result.append({
                "email": str(item.get("email") or item.get("comment") or "unnamed"),
                "sub_id": str(item.get("subId") or ""),
                "enabled": bool(item.get("enable", False)),
            })
        return result
