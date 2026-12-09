"""permsync: seed BookStack, run the measurement, answer probes with an LLM, write the report."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_env(path: str) -> dict:
    return dict(line.strip().split("=", 1) for line in Path(path).read_text().splitlines() if "=" in line)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="permsync")
    ap.add_argument("--env", default=".bookstack.env")
    ap.add_argument("--state", default=".seed.json", help="ids and test tokens written by 'seed'")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed", help="create roles, users, tokens, content and webhook in a fresh BookStack")
    m = sub.add_parser("measure", help="run data/scenario.json against BookStack")
    m.add_argument("--out", default="results")
    a = sub.add_parser("answer", help="answer the probe questions with claude -p (stale vs checked retrieval)")
    a.add_argument("--results", default="results")
    a.add_argument("--model", default="haiku")
    a.add_argument("--mode", default="replay", choices=["replay", "record", "live"])
    r = sub.add_parser("report", help="write results/report.md and the README tables")
    r.add_argument("--results", default="results")
    args = ap.parse_args(argv)

    if args.cmd == "seed":
        from .seed import seed
        st = seed(load_env(args.env))
        Path(args.state).write_text(json.dumps(st, indent=1) + "\n")
        print(f"seeded {len(st['pages'])} pages, {len(st['users'])} users, {len(st['roles'])} roles")
    elif args.cmd == "measure":
        from .measure import run
        run(load_env(args.env), json.loads(Path(args.state).read_text()), ROOT / "data" / "scenario.json",
            Path(args.out))
    elif args.cmd == "answer":
        from .answer import run as answer
        answer(Path(args.results), args.model, args.mode)
    elif args.cmd == "report":
        from .report import run as report
        report(Path(args.results))
