"""Compare the deterministic part of two measurement runs (CI: committed results vs a fresh run).

Timings and API call counts are left out; everything that says which strategy served which
user-page pair, which webhook events arrived and what retrieval returned must match."""

import json
import sys
from pathlib import Path


def project(path: Path) -> list[dict]:
    out = []
    for line in (path / "events.jsonl").read_text().splitlines():
        e = json.loads(line)
        row = {k: e[k] for k in ("event", "change", "webhook_payloads", "after_full_sync_consistent")}
        row["strategies"] = {s: {k: r[k] for k in ("leaks", "misses", "content_fresh", "consistent", "events_seen")}
                             for s, r in e["strategies"].items()}
        if e.get("probe"):
            row["probe"] = {s: {"pages": [c["page"] for c in r["chunks"]], "leaked": r["leaked_chunks"],
                                "fact": r["fact_retrieved"]} for s, r in e["probe"]["results"].items()}
        out.append(row)
    return out


def main(a: str, b: str) -> int:
    pa, pb = project(Path(a)), project(Path(b))
    bad = 0
    for ra, rb in zip(pa, pb):
        if ra != rb:
            bad += 1
            print(f"DIFF {ra['event']}:\n  committed {json.dumps(ra, sort_keys=True)}\n  fresh     {json.dumps(rb, sort_keys=True)}")
    if len(pa) != len(pb):
        print(f"DIFF number of events {len(pa)} vs {len(pb)}")
        bad += 1
    print(f"{len(pa)} events compared, {bad} differ")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
