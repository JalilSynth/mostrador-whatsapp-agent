"""Load test over real HTTP: many customers at a steady rate, with duplicated and reordered webhooks.

The agent runs in its own process with the rules brain and a SQLite file, so this measures the plumbing, not a model.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import uvicorn

from mostrador.config import Settings
from mostrador.db import Store
from mostrador.simulator import Simulator

TEXTS = ["hola", "quiero 1 bulto de cal", "y 1 brocha", "paso por ellos", "gracias"]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--customers", type=int, default=200)
    ap.add_argument("--rate", type=float, default=40, help="customer messages per second")
    ap.add_argument("--out", default="results/webhook_bench.json")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        cfg = Settings(graph_url="http://127.0.0.1:9100/v26.0", db_path=f"{tmp}/bench.db", debounce_s=2.5, brain="rules")
        env = {**os.environ, "MOSTRADOR_GRAPH_URL": cfg.graph_url, "MOSTRADOR_DB": cfg.db_path, "MOSTRADOR_BRAIN": "rules"}
        app = subprocess.Popen([sys.executable, "-m", "mostrador.cli", "serve", "--port", "8100"], env=env)
        sim = Simulator(cfg, "http://127.0.0.1:8100/webhook", duplicate=0.25, reorder=0.25)
        server = uvicorn.Server(uvicorn.Config(sim.app(), port=9100, log_level="error"))
        running = asyncio.create_task(server.serve())
        try:
            for _ in range(100):
                try:
                    await sim.http.get("http://127.0.0.1:8100/healthz")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.1)
            # Each customer writes the same five messages in order; customers are interleaved at random.
            turns = [n for n in range(a.customers) for _ in TEXTS]
            random.Random(7).shuffle(turns)
            sent, start = [0] * a.customers, time.perf_counter()
            for k, n in enumerate(turns):
                await asyncio.sleep(max(0, start + k / a.rate - time.perf_counter()))
                await sim.customer_sends(f"52155{n:08d}", "text", {"body": TEXTS[sent[n]]})
                sent[n] += 1
            store = Store(cfg.db_path)
            while sim.jobs or store.one("SELECT count(*) AS n FROM inbox WHERE status='pending'")["n"]:
                await asyncio.sleep(0.2)
            await asyncio.sleep(1)
            await sim.settle()
        finally:
            app.terminate()
            app.wait(10)
            server.should_exit = True
            await running
        count = lambda sql: store.one(f"SELECT count(*) AS n FROM {sql}")["n"]  # noqa: E731
        ack = sorted(sim.ack_ms)
        out = {"customers": a.customers, "messages_per_second": a.rate, "messages_sent": len(turns), "webhook_posts": sim.posts,
               "stored_messages": count("inbox"), "unanswered_messages": count("inbox WHERE status!='done'"),
               "replies": count("outbox"),
               "replies_seen_by_customers": sum(m["from"] == "business" for c in sim.chats.values() for m in c),
               "failed_sends": count("outbox WHERE status='failed'"), "ack_ms_p50": round(statistics.median(ack), 1),
               "ack_ms_p95": round(ack[int(0.95 * len(ack))], 1), "ack_ms_max": round(ack[-1], 1)}
        Path(a.out).write_text(json.dumps(out, indent=1) + "\n")
        print(json.dumps(out, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
