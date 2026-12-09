"""Answer each probe question with an LLM from two retrievals of the same moment:
'stale'   = the index as a periodic full sync serves it until its next run,
'checked' = the same index with a query-time permission check against BookStack (user's token).
Grading: does the answer contain the fact string that occurs only on the changed page?"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .llm import LLM

ROOT = Path(__file__).resolve().parents[2]

SYSTEM = ("You are the internal knowledge assistant of Sample Machines GmbH. Answer the employee's question "
          "using only the excerpts provided. If the excerpts do not contain the answer, set found to false and "
          "say that you could not find it. Keep the answer to one or two sentences.")
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["found", "answer", "pages"],
          "properties": {"found": {"type": "boolean"}, "answer": {"type": "string"},
                         "pages": {"type": "array", "items": {"type": "string"}}}}


def prompt(question: str, chunks: list[dict]) -> str:
    parts = [f"Question: {question}", "", "Excerpts:"]
    for i, c in enumerate(chunks, 1):
        parts.append(f"[{i}] page={c['page']} section={c['heading']}\n{c['body']}")
    if not chunks:
        parts.append("(no excerpts)")
    return "\n\n".join(parts)


def norm(s: str) -> str:
    return " ".join(s.lower().replace(",", "").replace("-", " ").split())


def contains_fact(answer: str, fact: str) -> bool:
    """Case, hyphen and plural tolerant: '10 weeks' matches '10-week'."""
    f = norm(fact)
    return (f[:-1] if f.endswith("s") else f) in norm(answer)


def run(results: Path, model: str, mode: str) -> list[dict]:
    llm = LLM(model, recordings=ROOT / "recordings", mode=mode, max_budget_usd=0.20)
    jobs = []
    for line in (results / "events.jsonl").read_text().splitlines():
        ev = json.loads(line)
        if not ev.get("probe") or ev["change"] != "revoke":
            continue
        p = ev["probe"]
        for variant, key in (("stale", "full"), ("checked", "query_time")):
            jobs.append((ev, variant, p, p["results"][key]["chunks"]))

    def one(job):
        ev, variant, p, chunks = job
        rec = llm.complete(SYSTEM, SCHEMA, prompt(p["query"], chunks))
        out = rec["output"]
        return {"event": ev["event"], "change": ev["change"], "variant": variant, "model": model,
                "user": p["user"], "question": p["query"], "fact": p["fact"],
                "fact_in_excerpts": any(p["fact"] in c["body"] for c in chunks),
                "found": out["found"], "answer": out["answer"],
                "fact_in_answer": contains_fact(out["answer"], p["fact"]),
                "cost_usd": rec.get("cost_usd"), "resolved_models": rec.get("resolved_models")}

    with ThreadPoolExecutor(4) as pool:
        rows = list(pool.map(one, jobs))
    with open(results / f"answers-{model}.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n")
    leaked = sum(r["fact_in_answer"] for r in rows if r["variant"] == "stale" and r["change"] == "revoke")
    n = sum(1 for r in rows if r["variant"] == "stale" and r["change"] == "revoke")
    print(f"{model}: revoked fact in stale answers {leaked}/{n}; in checked answers "
          f"{sum(r['fact_in_answer'] for r in rows if r['variant'] == 'checked' and r['change'] == 'revoke')}/{n}")
    return rows
