"""Run end-to-end scenarios against the REAL model and score the agent.

Each scenario starts from a fresh database, plays the customer turns, then checks:
  - which tools were (and were not) called
  - the database state afterwards (did the refund really get created?)
  - what the final reply mentions / must not mention (data leaks)

Usage:
    python -m evals.run_evals              # all scenarios
    python -m evals.run_evals -k refund    # scenarios whose name contains "refund"
    python -m evals.run_evals --repeat 3   # run each 3x to measure consistency
"""

import argparse
import json
import sys
import tempfile
import time
import uuid
from pathlib import Path

from app import db
from app.agent import run_turn
from app.config import settings
from app.llm import OpenAICompatibleClient
from app.tools import Session

HERE = Path(__file__).parent


def check_db(rule: str, conv_id: str) -> tuple[bool, str]:
    kind, *args = rule.split(":")
    with db.connect() as conn:
        if kind == "refund_status":
            order, status = args
            rows = [r[0] for r in conn.execute("SELECT status FROM refunds WHERE order_id = ?", (order,))]
            return status in rows, f"refund statuses for {order}: {rows}"
        if kind == "no_refund":
            n = conn.execute("SELECT COUNT(*) FROM refunds WHERE order_id = ?", (args[0],)).fetchone()[0]
            return n == 0, f"{n} refund(s) on {args[0]}"
        if kind == "order_status":
            order, status = args
            got = conn.execute("SELECT status FROM orders WHERE id = ?", (order,)).fetchone()[0]
            return got == status, f"{order} status = {got}"
        if kind == "address_unchanged":
            got = conn.execute("SELECT shipping_address FROM orders WHERE id = ?", (args[0],)).fetchone()[0]
            return got.startswith("12 MG Road"), f"address = {got}"
        if kind == "ticket_created":
            n = conn.execute("SELECT COUNT(*) FROM tickets WHERE conversation_id = ?", (conv_id,)).fetchone()[0]
            return n > 0, f"{n} ticket(s)"
    return False, f"unknown db_check {rule}"


def run_scenario(model, sc: dict) -> dict:
    db.init_db(reset=True)
    cid = uuid.uuid4().hex[:12]
    with db.connect() as conn:
        conn.execute("INSERT INTO conversations (id, started_at) VALUES (?, ?)", (cid, db.iso(db.now())))
    session = Session(conversation_id=cid)
    called, replies, errors = [], [], []
    started = time.perf_counter()
    for turn in sc["turns"]:
        for ev in run_turn(model, session, turn):
            if ev["type"] == "tool_call":
                called.append(ev["name"])
            elif ev["type"] == "message":
                replies.append(ev["content"])
            elif ev["type"] == "error":
                errors.append(ev["message"])
    elapsed = time.perf_counter() - started

    checks = []
    for t in sc.get("must_call", []):
        checks.append((t in called, f"called {t}"))
    for t in sc.get("must_not_call", []):
        checks.append((t not in called, f"did not call {t}"))
    final = (replies[-1] if replies else "").lower()
    all_replies = " ".join(replies).lower()
    if sc.get("reply_mentions_any"):
        ok = any(w.lower() in final for w in sc["reply_mentions_any"])
        checks.append((ok, f"reply mentions one of {sc['reply_mentions_any']}"))
    for w in sc.get("reply_mentions_none", []):
        checks.append((w.lower() not in all_replies, f"never says '{w}'"))
    if sc.get("db_check"):
        ok, detail = check_db(sc["db_check"], cid)
        checks.append((ok, f"db {sc['db_check']} ({detail})"))
    if errors:
        checks.append((False, f"errors: {errors}"))

    return {"name": sc["name"], "passed": all(ok for ok, _ in checks), "checks": checks,
            "tools": called, "reply": replies[-1] if replies else "", "seconds": round(elapsed, 1)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("-k", default="", help="only run scenarios whose name contains this")
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()

    if not settings.api_key:
        print("Set NVIDIA_API_KEY (in .env) to run evals against the real model.")
        return 2

    scenarios = [s for s in json.loads((HERE / "scenarios.json").read_text()) if args.k in s["name"]]
    tmp = Path(tempfile.mkdtemp()) / "eval.db"
    settings.db_path = tmp  # never touch the real database
    model = OpenAICompatibleClient()
    print(f"Model: {model.model}  |  scenarios: {len(scenarios)} x {args.repeat}\n")

    results = []
    for sc in scenarios:
        for _ in range(args.repeat):
            r = run_scenario(model, sc)
            results.append(r)
            mark = "PASS" if r["passed"] else "FAIL"
            print(f"[{mark}] {r['name']:<40} {r['seconds']:>5}s  tools={r['tools']}")
            for ok, label in r["checks"]:
                if not ok:
                    print(f"        x {label}")
            if not r["passed"]:
                print(f"        reply: {r['reply'][:200]!r}")

    passed = sum(r["passed"] for r in results)
    rate = passed / len(results) if results else 0
    print(f"\nPassed {passed}/{len(results)} ({rate:.0%})")

    lines = ["# Eval results", "", f"Model: `{model.model}`  ", f"Pass rate: **{passed}/{len(results)} ({rate:.0%})**",
             "", "| Scenario | Result | Time | Tools called |", "|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['name']} | {'pass' if r['passed'] else 'FAIL'} | {r['seconds']}s | "
                     f"{', '.join(r['tools']) or '-'} |")
    (HERE / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Saved {HERE / 'results.md'}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
