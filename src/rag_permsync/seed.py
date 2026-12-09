"""Seed a fresh BookStack: roles, users with API tokens, books/chapters/pages from the corpus,
entity permissions from data/layout.json, and a webhook to the local receiver.

API tokens and the webhook have no REST endpoint in BookStack, so they are inserted with SQL
through `docker exec` into the MariaDB container (test instance only).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .bookstack import BookStack

ROOT = Path(__file__).resolve().parents[2]
ROLE_PERMS = ["access-api", "page-view-all", "chapter-view-all", "book-view-all", "bookshelf-view-all"]
NO_ACCESS = {"view": False, "create": False, "update": False, "delete": False}


def read_doc(slug: str) -> dict:
    text = (ROOT / "corpus" / "docs" / f"{slug}.md").read_text(encoding="utf-8")
    _, front, body = text.split("---", 2)
    meta = {}
    for line in front.strip().splitlines():
        k, v = line.split(":", 1)
        meta[k.strip()] = v.strip()
    groups = [g.strip() for g in meta["groups"].strip("[]").split(",")]
    return {"slug": slug, "title": meta["title"], "groups": groups, "markdown": body.strip() + "\n"}


def sql(container: str, query: str) -> str:
    return subprocess.run(["docker", "exec", container, "mariadb", "-ubookstack", "-pbookstack", "bookstack",
                           "-N", "-e", query], check=True, capture_output=True, text=True, timeout=60).stdout


def bcrypt(app_container: str, secret: str) -> str:
    return subprocess.run(["docker", "exec", app_container, "php", "-r",
                           "echo password_hash($argv[1], PASSWORD_BCRYPT, ['cost' => 4]);", "--", secret],
                          check=True, capture_output=True, text=True, timeout=60).stdout.strip()


def add_token(env: dict, user_id: int, name: str) -> tuple[str, str]:
    token_id, secret = f"{name}-token", f"{name}-secret-not-a-real-secret"
    h = bcrypt(env["BS_APP_CONTAINER"], secret)
    sql(env["BS_DB_CONTAINER"], f"DELETE FROM api_tokens WHERE token_id='{token_id}'; "
        f"INSERT INTO api_tokens (name, token_id, secret, user_id, expires_at, created_at, updated_at) "
        f"VALUES ('{name}', '{token_id}', '{h}', {user_id}, '2099-01-01', NOW(), NOW());")
    return token_id, secret


def entity_perms(allow: list[str], role_ids: dict[str, int]) -> dict:
    return {"fallback_permissions": {"inheriting": False, **NO_ACCESS},
            "role_permissions": [{"role_id": role_ids[r], "view": True, "create": False, "update": False,
                                  "delete": False} for r in allow]}


def seed(env: dict) -> dict:
    admin_id, admin_secret = add_token(env, 1, "admin")
    bs = BookStack(env["BS_URL"], admin_id, admin_secret)
    layout = json.loads((ROOT / "data" / "layout.json").read_text())
    directory = json.loads((ROOT / "corpus" / "directory.json").read_text())["users"]

    role_ids = {}
    for name in layout["roles"]:
        r = bs.post("roles", {"display_name": f"{name} group", "description": f"group {name}", "permissions": ROLE_PERMS})
        role_ids[name] = r["id"]
    users = {}
    for login, u in directory.items():
        created = bs.post("users", {"name": u["name"], "email": f"{login}@example.com",
                                    "password": f"{login}-password-0000", "roles": [role_ids[g] for g in u["groups"]]})
        tid, sec = add_token(env, created["id"], login)
        users[login] = {"id": created["id"], "token_id": tid, "token_secret": sec}

    pages, books, chapters = {}, {}, {}

    def add_page(spec, book_id=None, chapter_id=None):
        slug = spec if isinstance(spec, str) else spec["slug"]
        doc = read_doc(slug)
        body = {"name": doc["title"], "markdown": doc["markdown"]}
        body.update({"chapter_id": chapter_id} if chapter_id else {"book_id": book_id})
        p = bs.post("pages", body)
        pages[slug] = p["id"]
        if isinstance(spec, dict) and spec.get("allow"):
            bs.put(f"content-permissions/page/{p['id']}", entity_perms(spec["allow"], role_ids))

    for b in layout["books"]:
        book = bs.post("books", {"name": b["name"]})
        books[b["name"]] = book["id"]
        if b.get("allow"):
            bs.put(f"content-permissions/book/{book['id']}", entity_perms(b["allow"], role_ids))
        for spec in b.get("pages", []):
            add_page(spec, book_id=book["id"])
        for c in b.get("chapters", []):
            ch = bs.post("chapters", {"book_id": book["id"], "name": c["name"]})
            chapters[c["name"]] = ch["id"]
            if c.get("allow"):
                bs.put(f"content-permissions/chapter/{ch['id']}", entity_perms(c["allow"], role_ids))
            for spec in c.get("pages", []):
                add_page(spec, chapter_id=ch["id"])

    if env.get("HOOK_URL"):
        sql(env["BS_DB_CONTAINER"],
            "DELETE FROM webhook_tracked_events; DELETE FROM webhooks; "
            f"INSERT INTO webhooks (name, active, endpoint, timeout, last_error, created_at, updated_at) "
            f"VALUES ('permsync', 1, '{env['HOOK_URL']}', 3, '', NOW(), NOW()); "
            "INSERT INTO webhook_tracked_events (webhook_id, event, created_at, updated_at) "
            "SELECT id, 'all', NOW(), NOW() FROM webhooks WHERE name='permsync';")
    state = {"admin": {"token_id": admin_id, "token_secret": admin_secret}, "roles": role_ids,
             "users": users, "pages": pages, "books": books, "chapters": chapters}
    return state


def expected_visibility() -> set[tuple[str, str]]:
    """(login, page slug) pairs from the corpus front matter and the directory (seed-time truth)."""
    directory = json.loads((ROOT / "corpus" / "directory.json").read_text())["users"]
    out = set()
    for f in (ROOT / "corpus" / "docs").glob("*.md"):
        groups = set(read_doc(f.stem)["groups"])
        for login, u in directory.items():
            if groups & set(u["groups"]):
                out.add((login, f.stem))
    return out
