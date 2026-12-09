"""Run the scenario against a live BookStack and record, per event and strategy, whether the index
matches BookStack's own enforcement afterwards (checked with each user's own API token)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import index, scenario, sync
from .bookstack import BookStack, NotFound

STRATEGIES = ["timestamp", "auditlog", "webhook"]
SCHEMAS = ["s_full"] + [f"s_{s}" for s in STRATEGIES]


def clone(conn, src: str, dst: str) -> None:
    with conn.transaction():
        conn.execute(f"TRUNCATE {dst}.pages, {dst}.chunks, {dst}.user_roles, {dst}.state")
        conn.execute(f"INSERT INTO {dst}.pages SELECT * FROM {src}.pages")
        conn.execute(f"INSERT INTO {dst}.chunks (id, page_id, heading, body, allowed_roles) "
                     f"SELECT id, page_id, heading, body, allowed_roles FROM {src}.chunks")
        conn.execute(f"SELECT setval(pg_get_serial_sequence('{dst}.chunks', 'id'), "
                     f"(SELECT coalesce(max(id), 0) + 1 FROM {src}.chunks), false)")
        conn.execute(f"INSERT INTO {dst}.user_roles SELECT * FROM {src}.user_roles")
        conn.execute(f"INSERT INTO {dst}.state SELECT * FROM {src}.state")


def user_clients(env: dict, st: dict) -> dict[str, BookStack]:
    return {login: BookStack(env["BS_URL"], u["token_id"], u["token_secret"]) for login, u in st["users"].items()}


def truth(clients: dict[str, BookStack]) -> set[tuple[str, int]]:
    return {(login, p["id"]) for login, c in clients.items() for p in c.list_all("pages")}


def query_time_filter(results: list[dict], client: BookStack, k: int) -> tuple[list[dict], int]:
    """Keep only results whose page the user can open in BookStack right now (one GET per page)."""
    allowed, kept, calls0 = {}, [], client.calls
    for r in results:
        if r["page_id"] not in allowed:
            try:
                client.get(f"pages/{r['page_id']}")
                allowed[r["page_id"]] = True
            except NotFound:
                allowed[r["page_id"]] = False
        if allowed[r["page_id"]]:
            kept.append(r)
        if len(kept) == k:
            break
    return kept, client.calls - calls0


def webhook_last_error(env: dict) -> str:
    from .seed import sql
    out = sql(env["BS_DB_CONTAINER"], "SELECT last_error FROM webhooks WHERE name='permsync'").strip()
    return out.split(" for ")[0][:120]


def compare(ix: index.Index, tr: set, logins: set, slug_by_id: dict) -> dict:
    vis = {(u, p) for u, p in ix.visible() if u in logins}
    return {"leaks": sorted(f"{u}:{slug_by_id.get(p, p)}" for u, p in vis - tr),
            "misses": sorted(f"{u}:{slug_by_id.get(p, p)}" for u, p in tr - vis)}


def probe_result(rows: list[dict], login: str, tr: set, fact: str, slug_by_id: dict) -> dict:
    return {"chunks": [{"page": slug_by_id.get(r["page_id"], r["page_id"]), "heading": r["heading"], "body": r["body"]}
                       for r in rows],
            "leaked_chunks": sum((login, r["page_id"]) not in tr for r in rows),
            "fact_retrieved": any(fact in r["body"] for r in rows)}


def run(env: dict, st: dict, scenario_path: Path, out: Path, k: int = 5, log=print) -> list[dict]:
    admin = BookStack(env["BS_URL"], st["admin"]["token_id"], st["admin"]["token_secret"])
    conn = index.connect(env["PERMSYNC_DSN"])
    for s in SCHEMAS:
        index.setup(conn, s)
    ixs = {s: index.Index(conn, s) for s in SCHEMAS}
    conns = {name: sync.Connector(admin, ixs[f"s_{name}"]) for name in ["full"] + STRATEGIES}
    rx = sync.WebhookReceiver(int(env["HOOK_PORT"]))
    clients = user_clients(env, st)
    logins = set(clients)
    slug_by_id = {v: k2 for k2, v in st["pages"].items()}
    events = json.loads(scenario_path.read_text())["events"]
    rows = []

    def resync() -> dict:
        # The incremental cursor is the server second in which this full sync starts, compared
        # with '>='; a gap of more than one second keeps the last change out of that second.
        time.sleep(1.1)
        t, c0 = time.monotonic(), admin.calls
        conns["full"].full()
        res = {"seconds": round(time.monotonic() - t, 3), "api_calls": admin.calls - c0}
        for s in STRATEGIES:
            clone(conn, "s_full", f"s_{s}")
        time.sleep(1.1)  # and the next change lands in a later second than the cursor
        return res

    full0 = resync()
    tr0 = truth(clients)
    base = compare(ixs["s_full"], tr0, logins, slug_by_id)
    log(f"initial full sync: {full0['api_calls']} calls, {full0['seconds']} s, leaks {len(base['leaks'])}, misses {len(base['misses'])}")
    rx.drain(1.0)
    for ev in events:
        src_page = st["pages"].get(ev.get("page", ""), None)
        down = ev.get("webhook_receiver_down", False)
        if down:
            rx.close()
        t0 = time.monotonic()
        c0 = admin.calls
        scenario.apply(admin, st, ev)
        apply_s = time.monotonic() - t0
        if down:  # receiver back; BookStack does not redeliver (sync queue, no retry)
            rx = sync.WebhookReceiver(int(env["HOOK_PORT"]))
            time.sleep(3.0)
        payloads = rx.drain(2.0)
        tr = truth(clients)
        row = {"event": ev["id"], "kind": ev["kind"], "change": ev["change"], "description": ev["description"],
               "apply_calls": admin.calls - c0, "apply_seconds": round(apply_s, 3),
               "webhook_receiver_down": down,
               "webhook_last_error": webhook_last_error(env) if down else None,
               "webhook_payloads": [p["event"] for _, p in payloads],
               "webhook_arrival_seconds": round(max((a - t0 for a, _ in payloads), default=-1), 3),
               "strategies": {}}
        src_updated = None
        if src_page and ev["kind"] != "page_delete":
            src_updated = admin.get(f"pages/{src_page}")["updated_at"]
        # stale index = what a periodic full sync serves until its next run
        stale = compare(ixs["s_full"], tr, logins, slug_by_id)
        row["strategies"]["full"] = {**stale, "api_calls": 0, "seconds": 0.0, "events_seen": []}
        for name in STRATEGIES:
            ix, conn_ = ixs[f"s_{name}"], conns[name]
            t, c1 = time.monotonic(), admin.calls
            seen = []
            if name == "timestamp":
                conn_.timestamp()
            elif name == "auditlog":
                seen = [e["type"] for e in conn_.auditlog()]
            else:
                evs = sync.webhook_events([p for _, p in payloads])
                conn_.new_step()
                conn_.apply_events(evs)
                seen = [e["type"] for e in evs]
            row["strategies"][name] = {**compare(ix, tr, logins, slug_by_id), "api_calls": admin.calls - c1,
                                       "seconds": round(time.monotonic() - t, 3), "events_seen": seen}
        for name, res in row["strategies"].items():
            fresh = True
            if ev["kind"] == "page_edit":
                fresh = ixs[f"s_{name}"].pages().get(src_page, {}).get("updated_at") == src_updated
            res["content_fresh"] = fresh
            res["consistent"] = not res["leaks"] and not res["misses"] and fresh
        if ev.get("probe"):
            p = ev["probe"]
            row["probe"] = {**p, "results": {}}
            for name in ["full"] + STRATEGIES:
                hits = ixs[f"s_{name}"].search(p["user"], p["query"], k)
                row["probe"]["results"][name] = probe_result(hits, p["user"], tr, p["fact"], slug_by_id)
            cand = ixs["s_full"].search(p["user"], p["query"], 2 * k)
            t = time.monotonic()
            kept, calls = query_time_filter(cand, clients[p["user"]], k)
            qt = probe_result(kept, p["user"], tr, p["fact"], slug_by_id)
            qt.update({"check_calls": calls, "check_ms": round(1000 * (time.monotonic() - t), 1)})
            row["probe"]["results"]["query_time"] = qt
        row["resync"] = resync()
        after = compare(ixs["s_full"], tr, logins, slug_by_id)
        row["after_full_sync_consistent"] = not after["leaks"] and not after["misses"]
        rows.append(row)
        log(f"{ev['id']} {ev['change']:7s} " + " ".join(
            f"{n}={'ok' if r['consistent'] else 'STALE'}(+{len(r['leaks'])}/-{len(r['misses'])})"
            for n, r in row["strategies"].items()) + f" webhook={row['webhook_payloads']}")
        rx.drain(1.0)
    rx.close()
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "events.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    (out / "initial.json").write_text(json.dumps({"full_sync": full0, "baseline": base, "pages": len(st["pages"]),
                                                  "users": sorted(logins)}, indent=1, sort_keys=True) + "\n")
    return rows
