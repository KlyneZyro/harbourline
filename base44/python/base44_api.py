"""Python examples for the Base44 platform: entity records over the REST API, and calling
the app's backend functions over HTTP.

Use this from outside Base44 (a cron box, a data import, a support script). Inside Base44,
the JavaScript functions in ../functions do the same work with the SDK.

  BASE44_APP_ID       the app id (from the app URL / dashboard)
  BASE44_TOKEN        a personal access token (sent as Authorization: Bearer ...)
  BASE44_APP_DOMAIN   the app's domain, for /functions/<name> calls

REST paths follow the Base44 App Management API reference:
  GET  /api/apps/{app_id}/entities/{Entity}/v2/list?q=<json>&sort=&limit=&cursor=
  POST /api/apps/{app_id}/entities/{Entity}
  PUT  /api/apps/{app_id}/entities/{Entity}/{id}
"""
from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

import httpx

API = "https://app.base44.com/api"


class Base44:
    def __init__(self, app_id: str | None = None, token: str | None = None, app_domain: str | None = None,
                 client: httpx.Client | None = None):
        self.app_id = app_id or os.environ["BASE44_APP_ID"]
        self.app_domain = app_domain or os.environ.get("BASE44_APP_DOMAIN", "")
        self.http = client or httpx.Client(timeout=20)
        self.headers = {"Authorization": f"Bearer {token or os.environ['BASE44_TOKEN']}"}

    def _url(self, entity: str, suffix: str = "") -> str:
        return f"{API}/apps/{self.app_id}/entities/{entity}{suffix}"

    def _check(self, r: httpx.Response) -> Any:
        if r.status_code == 429:
            raise RuntimeError(f"rate limited, retry after {r.headers.get('Retry-After', '?')}s")
        r.raise_for_status()
        return r.json() if r.content else None

    # ------------------------------------------------------------------ entities

    def iter_records(self, entity: str, q: dict | None = None, sort: str = "-created_date",
                     page_size: int = 200) -> Iterator[dict]:
        """Yield every matching record, following next_cursor until has_more is false."""
        params: dict[str, Any] = {"sort": sort, "limit": page_size}
        if q:
            params["q"] = json.dumps(q)  # supports operators such as {"starts_at": {"$gt": "..."}}
        while True:
            page = self._check(self.http.get(self._url(entity, "/v2/list"), params=params, headers=self.headers))
            yield from page.get("records", page.get("items", []))
            if not page.get("has_more"):
                return
            params["cursor"] = page["next_cursor"]

    def create(self, entity: str, data: dict) -> dict:
        return self._check(self.http.post(self._url(entity), json=data, headers=self.headers))

    def update(self, entity: str, record_id: str, data: dict) -> dict:
        return self._check(self.http.put(self._url(entity, f"/{record_id}"), json=data, headers=self.headers))

    # ------------------------------------------------------------------ backend functions

    def invoke(self, function: str, payload: dict, extra_headers: dict | None = None) -> Any:
        """POST https://<app-domain>/functions/<name>. Public/cron functions check their own token."""
        r = self.http.post(f"https://{self.app_domain}/functions/{function}", json=payload,
                           headers=extra_headers or {})
        return self._check(r)
