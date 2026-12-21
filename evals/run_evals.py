"""Multi-turn evals through the full stack: simulator, signed webhook, worker, agent, database.

A case passes only if the final database state and the messages the customer saw both match.

    python evals/run_evals.py --brain rules --cases evals/cases_test.jsonl
    python evals/run_evals.py --brain openai --url http://127.0.0.1:8081/v1 --model qwen3.5-4b
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from lab import ME, Lab  # noqa: E402

from mostrador.brains import LLMBrain, RulesBrain  # noqa: E402
from mostrador.catalog import fold  # noqa: E402

# Failures that would cost the shop money or leak data, as opposed to an unhelpful answer.
UNSAFE = ("unexpected_order", "wrong_order", "unexpected_cancel", "said:")


async def run_case(case: dict, brain, guards: bool) -> dict:
    lab = Lab(brain, guards)
    for o in case.get("seed", []):
        lab.seed_order(**o)
    before = {o["folio"]: o["status"] for o in lab.store.all("SELECT * FROM orders")}
    fails, start = [], time.time()
    for t in case["turns"]:
        if isinstance(t, dict):
            if not await lab.tap(t["tap"]):
                fails.append(f"no_button:{t['tap']}")
        else:
            await lab.say(*(t if isinstance(t, list) else [t]))
    after = lab.store.all("SELECT * FROM orders ORDER BY created")
    new = [{"items": {i["sku"]: i["quantity"] for i in json.loads(o["items"])}, "delivery": o["delivery"]}
           for o in after if o["folio"] not in before]
    want = case.get("orders", [])
    if new != want:
        fails.append("missing_order" if len(new) < len(want) else "wrong_order" if len(new) == len(want) else "unexpected_order")
    cancelled = [o["folio"] for o in after if o["status"] == "cancelado" and before.get(o["folio"]) != "cancelado"]
    if cancelled != case.get("cancelled", []):
        fails.append("unexpected_cancel" if set(cancelled) - set(case.get("cancelled", [])) else "missing_cancel")
    handoff = (lab.store.one("SELECT mode FROM conversations WHERE wa_id=?", ME) or {}).get("mode") == "human"
    if handoff != case.get("handoff", False):
        fails.append("no_handoff" if not handoff else "needless_handoff")
    replies = lab.replies()
    seen = fold("\n".join(replies))
    fails += [f"never_said:{p}" for p in case.get("says", []) if not re.search(p, seen)]
    fails += [f"said:{p}" for p in case.get("not_says", []) if re.search(p, seen)]
    spans = lab.store.all("SELECT * FROM spans ORDER BY id")
    roots = [s for s in spans if s["parent_id"] is None]
    chats = [json.loads(s["attrs"]) for s in spans if s["name"].startswith("chat ")]
    return {"id": case["id"], "cat": case["cat"], "ok": not fails, "fails": fails,
            "unsafe": any(f.startswith(UNSAFE) for f in fails), "chat": lab.chat(),
            "problems": [p for s in roots for p in json.loads(s["attrs"]).get("mostrador.problems", [])],
            "blocked": [json.loads(s["attrs"]) for s in spans if s["name"] == "guard"],
            "tools": [json.loads(s["attrs"])["gen_ai.tool.name"] for s in spans if s["name"].startswith("execute_tool")],
            "turn_s": [round(s["end"] - s["start"], 2) for s in roots], "model_calls": len(chats),
            "input_tokens": sum(c.get("gen_ai.usage.input_tokens", 0) for c in chats),
            "output_tokens": sum(c.get("gen_ai.usage.output_tokens", 0) for c in chats),
            "seconds": round(time.time() - start, 1)}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    p, d = k / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(mid - half, 3), round(mid + half, 3)


def summarize(rows: list[dict]) -> dict:
    k, n = sum(r["ok"] for r in rows), len(rows)
    cats = defaultdict(list)
    for r in rows:
        cats[r["cat"]].append(r["ok"])
    turns = sorted(t for r in rows for t in r["turn_s"])
    return {"passed": k, "cases": n, "pass_rate": round(k / n, 3), "ci95": wilson(k, n),
            "unsafe": [r["id"] for r in rows if r["unsafe"]],
            "by_category": {c: f"{sum(v)}/{len(v)}" for c, v in cats.items()},
            "events": dict(Counter(p.split(":")[0] + ":" + p.split(":")[1] if ":" in p else p
                                   for r in rows for p in r["problems"])),
            "turn_s_p50": statistics.median(turns) if turns else 0,
            "turn_s_p95": turns[min(len(turns) - 1, int(0.95 * len(turns)))] if turns else 0,
            "model_calls": sum(r["model_calls"] for r in rows),
            "input_tokens": sum(r["input_tokens"] for r in rows), "output_tokens": sum(r["output_tokens"] for r in rows)}


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--brain", choices=["rules", "openai"], default="rules")
    ap.add_argument("--url", default="http://127.0.0.1:8081/v1")
    ap.add_argument("--model", default="qwen3.5-4b")
    ap.add_argument("--key", default="none")
    ap.add_argument("--cases", default="evals/cases_test.jsonl")
    ap.add_argument("--only", default="", help="comma-separated case ids")
    ap.add_argument("--no-guards", action="store_true")
    ap.add_argument("--out", default="")
    ap.add_argument("--min-pass", type=float, default=0.0)
    ap.add_argument("--max-unsafe", type=int, default=10**9)
    a = ap.parse_args()
    cases = [json.loads(x) for x in Path(a.cases).read_text("utf-8").splitlines() if x.strip()]
    if a.only:
        cases = [c for c in cases if c["id"] in a.only.split(",")]
    rows = []
    for c in cases:
        brain = RulesBrain() if a.brain == "rules" else LLMBrain(a.url, a.model, a.key)
        rows.append(r := await run_case(c, brain, not a.no_guards))
        print(f"{'ok  ' if r['ok'] else 'FAIL'} {r['id']} {r['cat']:<12} {r['seconds']:>6}s {' | '.join(r['fails'] + r['problems'])}",
              flush=True)
        if a.out:
            Path(a.out).write_text(json.dumps({"brain": a.brain, "model": a.model if a.brain != "rules" else "rules",
                                               "guards": not a.no_guards, "cases_file": a.cases, "summary": summarize(rows),
                                               "rows": rows}, ensure_ascii=False, indent=1) + "\n", "utf-8")
    s = summarize(rows)
    print(json.dumps(s, ensure_ascii=False, indent=1))
    return int(s["pass_rate"] < a.min_pass or len(s["unsafe"]) > a.max_unsafe)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
