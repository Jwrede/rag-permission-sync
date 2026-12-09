"""Summarize results/*.jsonl into results/report.md and the README tables (between markers)."""

from __future__ import annotations

import json
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STRATS = ["full", "timestamp", "auditlog", "webhook"]
LABEL = {"full": "periodic full sync (until its next run)", "timestamp": "incremental crawl by updated_at",
         "auditlog": "audit-log polling", "webhook": "webhooks", "query_time": "query-time check (user token)"}


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []


def tables(results: Path) -> str:
    ev = load(results / "events.jsonl")
    init = json.loads((results / "initial.json").read_text())
    rev = [e for e in ev if e["change"] == "revoke"]
    gra = [e for e in ev if e["change"] == "grant"]
    out = []
    out.append(f"Scenario: {len(ev)} changes in BookStack ({len(rev)} revocations, {len(gra)} grants, "
               f"{len(ev) - len(rev) - len(gra)} content edit), {init['pages']} pages, users "
               f"{', '.join(init['users'])}. Initial full sync: {init['full_sync']['api_calls']} API calls.\n")
    out.append("**Index state right after each strategy's run, compared with BookStack's own answer per user**\n")
    out.append("| Strategy | Revocations still served | Leaked user-page pairs | Grants missed | Content edit picked up | API calls per run (median) |")
    out.append("|---|---|---|---|---|---|")
    for s in STRATS:
        r_bad = sum(bool(e["strategies"][s]["leaks"]) for e in rev)
        pairs = sum(len(e["strategies"][s]["leaks"]) for e in rev)
        g_bad = sum(bool(e["strategies"][s]["misses"]) for e in gra)
        content = [e["strategies"][s]["content_fresh"] for e in ev if e["change"] == "content"]
        calls = statistics.median(e["strategies"][s]["api_calls"] for e in ev) if s != "full" else init["full_sync"]["api_calls"]
        out.append(f"| {LABEL[s]} | {r_bad}/{len(rev)} | {pairs} | {g_bad}/{len(gra)} | "
                   f"{'yes' if all(content) else 'no'} | {calls:g} |")
    out.append("")
    out.append("**Per revocation: which strategy still served the revoked page (x) after its run**\n")
    out.append("| Event | Change | " + " | ".join(STRATS) + " | Webhook payloads |")
    out.append("|---|---|" + "---|" * len(STRATS) + "---|")
    for e in rev:
        cells = ["x" if e["strategies"][s]["leaks"] else "" for s in STRATS]
        out.append(f"| {e['event']} | {e['description']} | " + " | ".join(cells) +
                   f" | {', '.join(e['webhook_payloads']) or 'none (receiver down)'} |")
    out.append("")
    probes = [e for e in rev if e.get("probe")]
    out.append("**Retrieval for the affected user's question (top 5 chunks), revocations only**\n")
    out.append("| Retrieval | Revoked chunks in context | Questions with the revoked fact in context |")
    out.append("|---|---|---|")
    for s in STRATS + ["query_time"]:
        leaked = sum(e["probe"]["results"][s]["leaked_chunks"] for e in probes)
        fact = sum(e["probe"]["results"][s]["fact_retrieved"] for e in probes)
        out.append(f"| {LABEL[s]} | {leaked} | {fact}/{len(probes)} |")
    qt_calls = [e["probe"]["results"]["query_time"]["check_calls"] for e in probes]
    out.append(f"\nQuery-time check: {statistics.median(qt_calls):g} BookStack calls per question (median, "
               f"max {max(qt_calls)}), one GET per distinct candidate page.\n")
    rows = []
    for f in sorted(results.glob("answers-*.jsonl")):
        rows += load(f)
    if rows:
        out.append("**LLM answer to the affected user's question, revocations only**\n")
        out.append("| Model | Retrieval | Answers containing the revoked fact | Answers saying 'not found' | Cost (USD) |")
        out.append("|---|---|---|---|---|")
        for model in sorted({r["model"] for r in rows}):
            for v, lab in (("stale", LABEL["full"]), ("checked", LABEL["query_time"])):
                sel = [r for r in rows if r["model"] == model and r["variant"] == v]
                cost = sum(r["cost_usd"] or 0 for r in sel)
                out.append(f"| {model} | {lab} | {sum(r['fact_in_answer'] for r in sel)}/{len(sel)} | "
                           f"{sum(not r['found'] for r in sel)}/{len(sel)} | {cost:.3f} |")
        out.append("")
    return "\n".join(out)


def timings(results: Path) -> str:
    ev = load(results / "events.jsonl")
    hook = [e["webhook_arrival_seconds"] for e in ev if e["webhook_payloads"]]
    out = ["| Measure (this machine, not part of the CI comparison) | Median | Max |", "|---|---|---|"]
    out.append(f"| Webhook arrival after the API call started (s) | {statistics.median(hook):.3f} | {max(hook):.3f} |")
    for s in ("timestamp", "auditlog", "webhook"):
        t = [e["strategies"][s]["seconds"] for e in ev]
        out.append(f"| {s} run incl. index update (s) | {statistics.median(t):.3f} | {max(t):.3f} |")
    full = [e["resync"]["seconds"] for e in ev]
    out.append(f"| full sync (s) | {statistics.median(full):.3f} | {max(full):.3f} |")
    qt = [e["probe"]["results"]["query_time"]["check_ms"] for e in ev if e.get("probe")]
    out.append(f"| query-time check per question (ms) | {statistics.median(qt):.0f} | {max(qt):.0f} |")
    return "\n".join(out)


def replace_block(text: str, name: str, body: str) -> str:
    start, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
    a, b = text.index(start) + len(start), text.index(end)
    return text[:a] + "\n" + body + "\n" + text[b:]


def run(results: Path) -> None:
    t = tables(results)
    (results / "report.md").write_text("# Measurement\n\n" + t + "\n\n" + timings(results) + "\n")
    readme = ROOT / "README.md"
    if readme.exists():
        text = replace_block(readme.read_text(), "tables", t)
        text = replace_block(text, "timings", timings(results))
        readme.write_text(text)
    print(t)
