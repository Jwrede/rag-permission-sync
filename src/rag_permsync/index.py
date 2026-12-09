"""Permission-aware index on PostgreSQL: one schema per sync strategy, row-level security on chunks.

The retrieval role permsync_reader has no BYPASSRLS; a chunk is visible when the page's allowed
role ids overlap the role ids of the user set in permsync.user (both copied from BookStack).
"""

from __future__ import annotations

import re

import psycopg

SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS {s};
DROP TABLE IF EXISTS {s}.chunks, {s}.pages, {s}.user_roles, {s}.state;
CREATE TABLE {s}.pages (page_id int PRIMARY KEY, book_id int, chapter_id int, slug text, title text,
  updated_at text, allowed_roles int[] NOT NULL);
CREATE TABLE {s}.chunks (id serial PRIMARY KEY, page_id int REFERENCES {s}.pages ON DELETE CASCADE,
  heading text, body text, allowed_roles int[] NOT NULL,
  tsv tsvector GENERATED ALWAYS AS (setweight(to_tsvector('english', coalesce(heading, '')), 'A') ||
                                    to_tsvector('english', body)) STORED);
CREATE INDEX ON {s}.chunks USING gin (tsv);
CREATE TABLE {s}.user_roles (user_id int PRIMARY KEY, login text UNIQUE, roles int[] NOT NULL);
CREATE TABLE {s}.state (k text PRIMARY KEY, v text);
ALTER TABLE {s}.chunks ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_allowed ON {s}.chunks FOR SELECT TO permsync_reader USING (
  allowed_roles && coalesce((SELECT roles FROM {s}.user_roles WHERE login = current_setting('permsync.user', true)), '{{}}'));
GRANT USAGE ON SCHEMA {s} TO permsync_reader;
GRANT SELECT ON {s}.chunks, {s}.user_roles TO permsync_reader;
"""


def connect(dsn: str) -> psycopg.Connection:
    return psycopg.connect(dsn, autocommit=True)


def setup(conn, schema: str) -> None:
    conn.execute("DO $$ BEGIN CREATE ROLE permsync_reader NOLOGIN NOBYPASSRLS; "
                 "EXCEPTION WHEN duplicate_object THEN NULL; END $$")
    conn.execute(SCHEMA_SQL.format(s=schema))


def split_markdown(md: str) -> list[tuple[str, str]]:
    """Split page markdown at '## ' headings into (heading, body) chunks."""
    parts, heading, buf = [], "", []
    for line in md.splitlines():
        if line.startswith("## "):
            if "".join(buf).strip():
                parts.append((heading, "\n".join(buf).strip()))
            heading, buf = line[3:].strip(), []
        elif not line.startswith("# "):
            buf.append(line)
    if "".join(buf).strip():
        parts.append((heading, "\n".join(buf).strip()))
    return parts


class Index:
    def __init__(self, conn, schema: str):
        self.conn, self.s = conn, schema

    def upsert_page(self, page: dict, roles: list[int]) -> None:
        with self.conn.transaction():
            self.conn.execute(f"DELETE FROM {self.s}.pages WHERE page_id = %s", (page["id"],))
            self.conn.execute(
                f"INSERT INTO {self.s}.pages VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (page["id"], page["book_id"], page.get("chapter_id") or None, page["slug"], page["name"],
                 page["updated_at"], roles))
            for heading, body in split_markdown(page.get("markdown") or ""):
                self.conn.execute(
                    f"INSERT INTO {self.s}.chunks (page_id, heading, body, allowed_roles) VALUES (%s,%s,%s,%s)",
                    (page["id"], heading, body, roles))

    def set_roles(self, page_id: int, roles: list[int]) -> None:
        with self.conn.transaction():
            self.conn.execute(f"UPDATE {self.s}.pages SET allowed_roles = %s WHERE page_id = %s", (roles, page_id))
            self.conn.execute(f"UPDATE {self.s}.chunks SET allowed_roles = %s WHERE page_id = %s", (roles, page_id))

    def delete_page(self, page_id: int) -> None:
        self.conn.execute(f"DELETE FROM {self.s}.pages WHERE page_id = %s", (page_id,))

    def page_ids(self) -> set[int]:
        return {r[0] for r in self.conn.execute(f"SELECT page_id FROM {self.s}.pages")}

    def pages(self) -> dict[int, dict]:
        rows = self.conn.execute(f"SELECT page_id, book_id, chapter_id, updated_at, allowed_roles FROM {self.s}.pages")
        return {r[0]: {"book_id": r[1], "chapter_id": r[2], "updated_at": r[3], "roles": list(r[4])} for r in rows}

    def set_user(self, user_id: int, login: str, roles: list[int]) -> None:
        self.conn.execute(
            f"INSERT INTO {self.s}.user_roles VALUES (%s,%s,%s) ON CONFLICT (user_id) DO UPDATE "
            f"SET login = excluded.login, roles = excluded.roles", (user_id, login, roles))

    def delete_user(self, user_id: int) -> None:
        self.conn.execute(f"DELETE FROM {self.s}.user_roles WHERE user_id = %s", (user_id,))

    def users(self) -> dict[str, list[int]]:
        return {r[0]: list(r[1]) for r in self.conn.execute(f"SELECT login, roles FROM {self.s}.user_roles")}

    def get_state(self, k: str, default: str | None = None) -> str | None:
        row = self.conn.execute(f"SELECT v FROM {self.s}.state WHERE k = %s", (k,)).fetchone()
        return row[0] if row else default

    def set_state(self, k: str, v: str) -> None:
        self.conn.execute(f"INSERT INTO {self.s}.state VALUES (%s,%s) ON CONFLICT (k) DO UPDATE SET v = excluded.v", (k, v))

    def visible(self) -> set[tuple[str, int]]:
        """(login, page_id) pairs the index would serve, computed the same way as the RLS policy."""
        rows = self.conn.execute(
            f"SELECT u.login, p.page_id FROM {self.s}.pages p JOIN {self.s}.user_roles u ON p.allowed_roles && u.roles")
        return {(r[0], r[1]) for r in rows}

    def search(self, login: str, query: str, k: int = 5) -> list[dict]:
        """Full-text search as permsync_reader under RLS for the given user."""
        words = [w for w in re.findall(r"[A-Za-z0-9]+", query.lower()) if len(w) > 2]
        if not words:
            return []
        q = " | ".join(words)
        with self.conn.transaction():
            self.conn.execute("SET LOCAL ROLE permsync_reader")
            self.conn.execute("SELECT set_config('permsync.user', %s, true)", (login,))
            rows = self.conn.execute(
                f"SELECT id, page_id, heading, body, ts_rank_cd(tsv, to_tsquery('english', %s)) AS r "
                f"FROM {self.s}.chunks WHERE tsv @@ to_tsquery('english', %s) ORDER BY r DESC, id LIMIT %s",
                (q, q, k)).fetchall()
        return [{"chunk_id": r[0], "page_id": r[1], "heading": r[2], "body": r[3]} for r in rows]
