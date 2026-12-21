"""Runs the real app against the simulator inside one process, with no ports and no network."""

from __future__ import annotations

import asyncio
import json
import time

import httpx

from mostrador.config import Settings
from mostrador.db import Store
from mostrador.server import create_app
from mostrador.simulator import Simulator
from mostrador.whatsapp import WhatsApp

ME, OTHER = "5215511110001", "5215511110002"


class Lab:
    def __init__(self, brain, guards: bool = True, debounce_s: float = 0.05, store: Store | None = None, **sim):
        self.cfg = Settings(graph_url="http://graph/v26.0", debounce_s=debounce_s, guards=guards, db_path=":memory:",
                            access_token="sim-token", app_secret="sim-secret", admin_token="sim-admin")
        self.store = store or Store(":memory:")
        self.sim = Simulator(self.cfg, "http://app/webhook", **sim)
        wa = WhatsApp(self.cfg.graph_url, self.cfg.phone_number_id, self.cfg.access_token,
                      transport=httpx.ASGITransport(self.sim.app()), backoff=0.01)
        self.app = create_app(self.cfg, self.store, brain, wa)
        self.sim.http = httpx.AsyncClient(transport=httpx.ASGITransport(self.app))
        self.worker = self.app.state.worker

    async def settle(self) -> None:
        while self.sim.jobs or self.worker.tasks:
            await self.sim.settle()
            await self.worker.idle()
            await asyncio.sleep(0)

    async def say(self, *texts: str, wa_id: str = ME) -> None:
        for n, t in enumerate(texts):
            await self.sim.customer_sends(wa_id, "text", {"body": t}, ts=time.time() + n * 0.001)
        await self.settle()

    async def tap(self, action: str, wa_id: str = ME) -> bool:
        """Tap a button of the latest message that has one. False when there is none."""
        for m in reversed(self.sim.chats.get(wa_id, [])):
            if m["from"] != "business" or m["payload"]["type"] != "interactive":
                continue
            for b in m["payload"]["interactive"]["action"]["buttons"]:
                if b["reply"]["id"].split(":")[0] == action:
                    await self.sim.customer_sends(wa_id, "interactive", {"type": "button_reply", "button_reply": b["reply"]})
                    await self.settle()
                    return True
            return False
        return False

    def chat(self, wa_id: str = ME) -> list[dict]:
        """What the customer saw, in order."""
        out = []
        for m in self.sim.chats.get(wa_id, []):
            if m["from"] == "customer":
                out.append({"from": "customer", "text": m["text"]})
            elif m["payload"]["type"] == "text":
                out.append({"from": "business", "text": m["payload"]["text"]["body"]})
            else:
                i = m["payload"]["interactive"]
                out.append({"from": "business", "text": i["body"]["text"],
                            "buttons": [b["reply"]["title"] for b in i["action"]["buttons"]]})
        return out

    def replies(self, wa_id: str = ME) -> list[str]:
        return [m["text"] for m in self.chat(wa_id) if m["from"] == "business"]

    def seed_order(self, folio: str, status: str, eta: str | None = None, other: bool = False) -> None:
        items = [{"sku": "CEM-GRIS-50", "name": "Cemento gris 50 kg", "quantity": 5, "price": 248.0}]
        self.store.run("INSERT INTO orders VALUES(?,?,?,?,?,?,?,?,?)", folio, OTHER if other else ME, status,
                       json.dumps(items), 1240.0, "domicilio", "Calle Encino 99, Col. Real", eta, time.time() - 86400)
