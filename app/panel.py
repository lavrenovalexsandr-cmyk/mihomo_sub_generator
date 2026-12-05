"""Read-only 3x-ui API adapter. POST is used only for the panel's read-only setting/all endpoint."""
from __future__ import annotations

from urllib.parse import quote, urlsplit, urlunsplit

import httpx


class PanelError(RuntimeError):
    pass


class ThreeXUI:
    def __init__(self, config: dict, timeout: float = 15.0):
        self.base_url = config["base_url"].rstrip("/") + "/"
        self.api_path = "/" + config["api_path"].strip("/") + "/"
        api_token = str(config.get("api_token") or "").strip()
        if not api_token:
            raise PanelError("3x-ui API token is not configured")
        self.client = httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            headers={"Authorization": f"Bearer {api_token}"},
        )

    def close(self):
        self.client.close()

    def _api_url(self, endpoint: str) -> str:
        return self.base_url + self.api_path.lstrip("/") + endpoint.lstrip("/")

    def _get(self, endpoint: str):
        try:
            response = self.client.get(self._api_url(endpoint))
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PanelError("3x-ui read request failed") from exc
        if isinstance(payload, dict) and payload.get("success") is False:
            raise PanelError("3x-ui returned an unsuccessful response")
        return payload.get("obj") if isinstance(payload, dict) and "obj" in payload else payload

    def _post_read(self, endpoint: str):
        # 3x-ui exposes setting/all as POST, but this controller only reads settings.
        try:
            response = self.client.post(self._api_url(endpoint), data={})
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PanelError("3x-ui settings read request failed") from exc
        if isinstance(payload, dict) and payload.get("success") is False:
            raise PanelError("3x-ui returned an unsuccessful settings response")
        return payload.get("obj") if isinstance(payload, dict) and "obj" in payload else payload

    def load_data(self) -> tuple[list[dict], dict]:
        raw_clients = self._get("clients/list")
        if isinstance(raw_clients, dict) and isinstance(raw_clients.get("clients"), list):
            raw_clients = raw_clients["clients"]
        if not isinstance(raw_clients, list):
            raise PanelError("Unexpected 3x-ui clients response format")

        settings = self._post_read("setting/all")
        if not isinstance(settings, dict):
            raise PanelError("Unexpected 3x-ui settings response format")

        clients = []
        for item in raw_clients:
            if not isinstance(item, dict):
                continue
            clients.append({
                "email": str(item.get("email") or item.get("comment") or "unnamed"),
                "sub_id": str(item.get("subId") or ""),
                "enabled": bool(item.get("enable", False)),
            })
        return clients, settings



    @staticmethod
    def standard_subscription_url(config: dict, settings: dict, sub_id: str) -> str:
        """Build the ordinary 3x-ui subscription URL for the selected client."""
        if not sub_id:
            raise PanelError("Selected client has no subscription ID")
        if str(settings.get("subEnable")).lower() not in {"true", "1"}:
            raise PanelError("Standard subscription is disabled in 3x-ui")

        custom_uri = str(settings.get("subURI") or "").strip()
        if custom_uri:
            base = custom_uri
        else:
            panel_host = urlsplit(config["base_url"]).hostname
            host = str(settings.get("subDomain") or panel_host or "").strip()
            if not host:
                raise PanelError("Cannot determine the public subscription hostname")
            try:
                port = int(settings.get("subPort") or 2096)
            except (TypeError, ValueError) as exc:
                raise PanelError("3x-ui returned an invalid subscription port") from exc
            if not 1 <= port <= 65535:
                raise PanelError("3x-ui returned an invalid subscription port")
            tls = bool(settings.get("subCertFile")) and bool(settings.get("subKeyFile"))
            scheme = "https" if tls else "http"
            host_part = f"[{host}]" if ":" in host and not host.startswith("[") else host
            default_port = 443 if tls else 80
            authority = host_part if port == default_port else f"{host_part}:{port}"
            path = str(settings.get("subPath") or "").strip()
            if not path.startswith("/"):
                raise PanelError("3x-ui standard subscription path is not configured")
            base = f"{scheme}://{authority}/{path.strip('/')}"

        try:
            parsed = urlsplit(base)
            _ = parsed.port
        except ValueError as exc:
            raise PanelError("3x-ui returned an invalid standard subscription URL") from exc
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise PanelError("3x-ui returned an invalid standard subscription URL")
        path = parsed.path.rstrip("/") + "/" + quote(sub_id, safe="")
        return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))

    @staticmethod
    def validate_non_recursive_subscription_url(
        config: dict,
        settings: dict,
        personal_url: str,
        standard_url: str,
    ) -> None:
        """Reject a provider URL that would be caught by the shared-subscription proxy."""
        clash_path = str(settings.get("subClashPath") or "").strip()
        if not clash_path.startswith("/"):
            raise PanelError("3x-ui personal Clash/Mihomo path is not configured")

        try:
            personal = urlsplit(personal_url)
            standard = urlsplit(standard_url)
        except ValueError as exc:
            raise PanelError("Cannot validate the subscription URLs") from exc

        configured_clash_path = "/" + clash_path.strip("/")
        personal_path = personal.path.rstrip("/")
        if configured_clash_path == "/" or configured_clash_path + "/" not in personal_path + "/":
            raise PanelError("Personal URL does not use the configured Clash/Mihomo path")

        same_host = (
            personal.hostname is not None
            and standard.hostname is not None
            and personal.hostname.lower() == standard.hostname.lower()
        )
        standard_prefix = standard.path.rstrip("/") + "/"
        overlaps_standard_path = (
            standard_prefix == "/"
            or personal_path == standard.path.rstrip("/")
            or personal_path.startswith(standard_prefix)
        )
        if same_host and overlaps_standard_path:
            raise PanelError("Personal Clash/Mihomo URL overlaps the standard subscription path")

    @staticmethod
    def subscription_url(config: dict, settings: dict, sub_id: str) -> str:
        if not sub_id:
            raise PanelError("Selected client has no subscription ID")
        enabled = settings.get("subClashEnable")
        if str(enabled).lower() not in {"true", "1"}:
            raise PanelError("Clash/Mihomo subscription is disabled in 3x-ui")

        custom_uri = str(settings.get("subClashURI") or "").strip()
        if custom_uri:
            base = custom_uri
        else:
            panel_host = urlsplit(config["base_url"]).hostname
            host = str(settings.get("subDomain") or panel_host or "").strip()
            if not host:
                raise PanelError("Cannot determine the public subscription hostname")
            try:
                port = int(settings.get("subPort") or 2096)
            except (TypeError, ValueError) as exc:
                raise PanelError("3x-ui returned an invalid subscription port") from exc
            if not 1 <= port <= 65535:
                raise PanelError("3x-ui returned an invalid subscription port")
            tls = bool(settings.get("subCertFile")) and bool(settings.get("subKeyFile"))
            scheme = "https" if tls else "http"
            host_part = f"[{host}]" if ":" in host and not host.startswith("[") else host
            default_port = 443 if tls else 80
            authority = host_part if port == default_port else f"{host_part}:{port}"
            path = str(settings.get("subClashPath") or "").strip()
            if not path:
                raise PanelError("3x-ui has no Clash/Mihomo subscription path configured")
            base = f"{scheme}://{authority}/{path.strip('/')}"

        try:
            parsed = urlsplit(base)
            _ = parsed.port
        except ValueError as exc:
            raise PanelError("3x-ui returned an invalid Clash/Mihomo subscription URL") from exc
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise PanelError("3x-ui returned an invalid Clash/Mihomo subscription URL")
        path = parsed.path.rstrip("/") + "/" + quote(sub_id, safe="")
        return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))
