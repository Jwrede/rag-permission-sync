"""Minimal BookStack REST API client (stdlib only) with a call counter."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request


class NotFound(Exception):
    pass


class BookStack:
    def __init__(self, url: str, token_id: str, token_secret: str, timeout: float = 30):
        self.url = url.rstrip("/")
        self.auth = f"Token {token_id}:{token_secret}"
        self.timeout = timeout
        self.calls = 0
        self.server_date: str | None = None  # Date header of the last response

    def request(self, method: str, path: str, body: dict | None = None, params: dict | None = None):
        url = f"{self.url}/api/{path.lstrip('/')}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": self.auth, "Content-Type": "application/json", "Accept": "application/json"})
        self.calls += 1
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    raw = r.read()
                    self.server_date = r.headers.get("Date")
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise NotFound(path) from None
                if e.code in (429, 502, 503) and attempt < 3:
                    time.sleep(1 + attempt)
                    continue
                raise RuntimeError(f"{method} {path}: HTTP {e.code} {e.read()[:300]!r}") from None

    def server_time(self) -> str:
        """BookStack server time as 'YYYY-MM-DD HH:MM:SS' (UTC), from the Date header of a cheap call."""
        from email.utils import parsedate_to_datetime
        self.get("system")
        return parsedate_to_datetime(self.server_date).strftime("%Y-%m-%d %H:%M:%S")

    def get(self, path, **params):
        return self.request("GET", path, params=params or None)

    def post(self, path, body):
        return self.request("POST", path, body)

    def put(self, path, body):
        return self.request("PUT", path, body)

    def delete(self, path):
        return self.request("DELETE", path)

    def list_all(self, path: str, **params) -> list[dict]:
        out, offset = [], 0
        while True:
            page = self.get(path, count=500, offset=offset, **params)
            out += page["data"]
            offset += len(page["data"])
            if not page["data"] or offset >= page["total"]:
                return out
