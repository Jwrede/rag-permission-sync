"""Connector BookStack -> index, with four ways to keep permissions current.

full       re-read everything (users, roles, all pages with their permission chain)
timestamp  incremental crawl: pages and users whose updated_at is newer than the cursor
auditlog   poll /api/audit-log for new events and re-evaluate what each event can affect
webhook    the same event handler, fed by BookStack webhooks pushed to a local receiver
"""

from __future__ import annotations

import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import acl
from .bookstack import BookStack, NotFound
from .index import Index

PAGE_EVENTS = {"page_create", "page_update", "page_restore", "page_move"}


def bs_time(ts: str) -> str:
    """BookStack ISO timestamp -> 'YYYY-MM-DD HH:MM:SS' for list filters."""
    return ts.replace("T", " ")[:19]


class Connector:
    def __init__(self, bs: BookStack, index: Index):
        self.bs, self.ix = bs, index
        self._perm_cache: dict[str, dict] = {}
        self._roles: dict[int, dict] | None = None

    # -- source reads -------------------------------------------------------------------------
    def roles(self, refresh: bool = False) -> dict[int, dict]:
        if self._roles is None or refresh:
            out = {}
            for r in self.bs.list_all("roles"):
                full = self.bs.get(f"roles/{r['id']}")
                out[r["id"]] = {"admin": full.get("system_name") == "admin",
                                "view_all": "page-view-all" in full.get("permissions", [])}
            self._roles = out
        return self._roles

    def perms(self, key: str) -> dict:
        if key not in self._perm_cache:
            kind, eid = key.split(":")
            try:
                self._perm_cache[key] = self.bs.get(f"content-permissions/{kind}/{eid}")
            except NotFound:
                self._perm_cache[key] = {}
        return self._perm_cache[key]

    def acl_for(self, page: dict) -> list[int]:
        keys = acl.chain_keys(page)
        return acl.allowed_roles(page, {k: self.perms(k) for k in keys}, self.roles())

    def sync_users(self, users: list[dict] | None = None) -> None:
        for u in users if users is not None else self.bs.list_all("users"):
            full = self.bs.get(f"users/{u['id']}")
            login = full["email"].split("@")[0]
            self.ix.set_user(full["id"], login, sorted(r["id"] for r in full.get("roles", [])))

    def index_page(self, page_id: int) -> None:
        try:
            page = self.bs.get(f"pages/{page_id}")
        except NotFound:
            self.ix.delete_page(page_id)
            return
        if page.get("draft"):
            return
        self.ix.upsert_page(page, self.acl_for(page))

    def reacl(self, pages: list[dict]) -> None:
        for p in pages:
            self.ix.set_roles(p["id"], self.acl_for(p))

    def new_step(self) -> None:
        self._perm_cache.clear()

    # -- strategies ---------------------------------------------------------------------------
    def full(self) -> None:
        self.new_step()
        started = self.bs.server_time()
        self.roles(refresh=True)
        known_users = {u["id"] for u in self.bs.list_all("users")}
        for uid in set(self.ix.conn.execute(f"SELECT user_id FROM {self.ix.s}.user_roles").fetchall()):
            if uid[0] not in known_users:
                self.ix.delete_user(uid[0])
        self.sync_users()
        pages = self.bs.list_all("pages")
        for p in pages:
            self.index_page(p["id"])
        for pid in self.ix.page_ids() - {p["id"] for p in pages}:
            self.ix.delete_page(pid)
        self.ix.set_state("ts_cursor", started)
        self.ix.set_state("user_cursor", started)
        log = self.bs.get("audit-log", sort="-id", count=1)["data"]
        self.ix.set_state("audit_cursor", str(log[0]["id"] if log else 0))

    def timestamp(self) -> None:
        """Cursor = server time at the start of the previous run; '>=' so that changes in the same
        second are fetched again rather than lost."""
        self.new_step()
        started = self.bs.server_time()
        cur = self.ix.get_state("ts_cursor", "1970-01-01 00:00:00")
        for p in self.bs.list_all("pages", **{"filter[updated_at:gte]": cur}):
            self.index_page(p["id"])
        self.ix.set_state("ts_cursor", started)
        ucur = self.ix.get_state("user_cursor", "1970-01-01 00:00:00")
        self.sync_users(self.bs.list_all("users", **{"filter[updated_at:gte]": ucur}))
        self.ix.set_state("user_cursor", started)

    def auditlog(self) -> list[dict]:
        self.new_step()
        cur = int(self.ix.get_state("audit_cursor", "0"))
        events = self.bs.list_all("audit-log", sort="+id", **{"filter[id:gt]": cur})
        handled = [{"type": e["type"], "entity": (e.get("loggable_type"), e.get("loggable_id"))} for e in events]
        self.apply_events(handled)
        if events:
            self.ix.set_state("audit_cursor", str(max(e["id"] for e in events)))
        return handled

    def apply_events(self, events: list[dict]) -> None:
        """events: {"type": activity type, "entity": (kind, id)}; kind in page/chapter/book/... or None."""
        roles_changed = any(e["type"].startswith("role_") for e in events)
        if roles_changed:
            self.roles(refresh=True)
        if any(e["type"].startswith("user_") for e in events) or roles_changed:
            known = {u["id"] for u in self.bs.list_all("users")}
            for (uid,) in self.ix.conn.execute(f"SELECT user_id FROM {self.ix.s}.user_roles").fetchall():
                if uid not in known:
                    self.ix.delete_user(uid)
            self.sync_users()
        if roles_changed:
            self.reacl(self.bs.list_all("pages"))
        if any(e["type"] == "recycle_bin_restore" for e in events):
            # the restore event names the deletion record, not the page: index pages that are back
            known = self.ix.page_ids()
            for p in self.bs.list_all("pages"):
                if p["id"] not in known:
                    self.index_page(p["id"])
        for e in events:
            kind, eid = e["entity"]
            t = e["type"]
            if t == "page_delete" and kind == "page":
                self.ix.delete_page(int(eid))
            elif t in PAGE_EVENTS and kind == "page":
                self.index_page(int(eid))
            elif t in ("permissions_update", "chapter_move", "chapter_update", "book_update", "book_sort",
                       "chapter_delete", "book_delete", "chapter_create", "book_create"):
                if kind == "page":
                    self.index_page(int(eid))
                elif kind in ("chapter", "book"):
                    pages = self.bs.list_all("pages", **{f"filter[{kind}_id]": eid})
                    stale = {pid for pid, p in self.ix.pages().items() if p[f"{kind}_id"] == int(eid)}
                    for p in pages:
                        if p["id"] in stale or t in ("chapter_move", "book_sort"):
                            self.index_page(p["id"])
                        else:
                            self.ix.set_roles(p["id"], self.acl_for(p))
                    for pid in stale - {p["id"] for p in pages}:
                        self.index_page(pid)  # moved away or deleted


def payload_entity(payload: dict) -> tuple[str | None, int | None]:
    """(kind, id) of a webhook's related_item; BookStack sends the morph type in related_item.type."""
    item = payload.get("related_item") or {}
    if "id" not in item:
        return None, None
    return item.get("type"), item["id"]


class WebhookReceiver:
    """Local HTTP endpoint for BookStack webhooks; payloads go into a queue with their arrival time."""

    def __init__(self, port: int):
        self.q: queue.Queue = queue.Queue()
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n)
                try:
                    outer.q.put((time.monotonic(), json.loads(body)))
                except ValueError:
                    pass
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("0.0.0.0", port), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def drain(self, wait: float = 0.0) -> list[tuple[float, dict]]:
        out, deadline = [], time.monotonic() + wait
        while True:
            try:
                out.append(self.q.get(timeout=max(0.0, deadline - time.monotonic()) if not out else 0.2))
            except queue.Empty:
                return out

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def webhook_events(payloads: list[dict]) -> list[dict]:
    return [{"type": p.get("event", ""), "entity": payload_entity(p)} for p in payloads]
