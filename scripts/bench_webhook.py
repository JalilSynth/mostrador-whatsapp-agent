"""Load test over real HTTP: many customers at once, with duplicated and reordered webhooks.

Uses the rules brain and a SQLite file, so it measures the plumbing and not a model.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import tempfile
import time
from pathlib import Path

import httpx
import uvicorn

from mostrador.config import Settings
from mostrador.server import create_app
from mostrador.simulator import Simulator


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--customers", type=int, default=200)
    ap.add_argument("--messages", type=int, default=5)
    ap.add_argument("--out", default="results/webhook_bench.json")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Settings(graph_url="http://127.0.0.1:9100/v26.0", db_path=f"{tmp}/bench.db", debounce_s=0.3, brain="rules")
        app = create_app(cfg)
        sim = Simulator(cfg, "http://127.0.0.1:8100/webhook", duplicate=0.25, reorder=0.25)
        sim.http = httpx.AsyncClient(timeout=60, limits=httpx.Limits(max_connections=50))
        servers = [uvicorn.Server(uvicorn.Config(x, port=p, log_level="error")) for x, p in ((app, 8100), (sim.app(), 9100))]
        running = [asyncio.create_task(s.serve()) for s in servers]
        while not all(s.started for s in servers):
            await asyncio.sleep(0.05)
        people = [f"52155{n:08d}" for n in range(a.customers)]
        texts = ["hola", "quiero 1 bulto de cal", "y 1 brocha", "paso por ellos", "gracias"]
        start = time.perf_counter()
        for m in range(a.messages):
            for p in people:
                await sim.customer_sends(p, "text", {"body": texts[m % len(texts)]}, ts=time.time() + m)
        store, worker = app.state.store, app.state.worker
        while sim.jobs or worker.tasks:
            await asyncio.sleep(0.05)
        took = time.perf_counter() - start
        inbox = store.all("SELECT status FROM inbox")
        ack = sorted(sim.ack_ms)
        out = {"customers": a.customers, "messages_sent": a.customers * a.messages, "webhook_posts": sim.posts,
               "stored_messages": len(inbox), "unanswered_messages": sum(i["status"] != "done" for i in inbox),
               "replies": store.one("SELECT count(*) AS n FROM outbox")["n"],
               "replies_seen_by_customers": sum(m["from"] == "business" for c in sim.chats.values() for m in c),
               "failed_sends": store.one("SELECT count(*) AS n FROM outbox WHERE status='failed'")["n"],
               "ack_ms_p50": round(statistics.median(ack), 1), "ack_ms_p95": round(ack[int(0.95 * len(ack))], 1),
               "ack_ms_max": round(ack[-1], 1), "seconds": round(took, 1), "posts_per_second": round(sim.posts / took, 1)}
        Path(a.out).write_text(json.dumps(out, indent=1) + "\n")
        print(json.dumps(out, indent=1))
        for s in servers:
            s.should_exit = True
        await asyncio.gather(*running)


if __name__ == "__main__":
    asyncio.run(main())
