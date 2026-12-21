"""A local stand-in for the WhatsApp Cloud API.

It accepts the same `POST /{version}/{phone_number_id}/messages` calls as Meta, enforces the documented limits
(body and button lengths, 24-hour window, 1,000 free service messages a month) and calls your webhook with
signed payloads, status updates and, when asked, the duplicates and reordering a real webhook has to survive.
"""

from __future__ import annotations

import asyncio
import json
import random
import secrets
import time
from importlib import resources

import httpx
from fastapi import FastAPI, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .config import Settings
from .whatsapp import WINDOW_S, sign


def problem(payload: dict) -> str | None:
    """First documented limit a message breaks, or None."""
    kind = payload.get("type")
    if kind == "text":
        n = len(payload["text"].get("body", ""))
        return None if 1 <= n <= 4096 else "text.body must have 1 to 4096 characters"
    if kind == "template":
        return None if payload["template"].get("name") else "template.name is required"
    if kind != "interactive":
        return f"Unsupported type {kind}"
    i = payload["interactive"]
    if i["type"] == "button":
        if not 1 <= len(i["body"]["text"]) <= 1024:
            return "interactive.body.text must have 1 to 1024 characters"
        titles = [b["reply"]["title"] for b in i["action"]["buttons"]]
        if not 1 <= len(titles) <= 3 or len(set(titles)) != len(titles):
            return "1 to 3 buttons with unique titles"
        if any(not 1 <= len(t) <= 20 for t in titles):
            return "Button title must have 1 to 20 characters"
        if any(len(b["reply"]["id"]) > 256 for b in i["action"]["buttons"]):
            return "Button id is limited to 256 characters"
        return None
    return f"Unsupported interactive type {i['type']}"


class Simulator:
    def __init__(self, cfg: Settings, webhook_url: str = "http://127.0.0.1:8000/webhook", transport=None,
                 duplicate: float = 0.0, reorder: float = 0.0, seed: int = 7):
        self.cfg, self.webhook_url = cfg, webhook_url
        self.http = httpx.AsyncClient(transport=transport, timeout=30)
        self.duplicate, self.reorder, self.rng = duplicate, reorder, random.Random(seed)
        self.chats: dict[str, list[dict]] = {}
        self.last_inbound: dict[str, float] = {}
        self.typing: dict[str, float] = {}
        self.service_delivered = 0
        self.posts = 0
        self.ack_ms: list[float] = []
        self.jobs: set[asyncio.Task] = set()

    def _bg(self, coro) -> None:
        t = asyncio.create_task(coro)
        self.jobs.add(t)
        t.add_done_callback(self.jobs.discard)

    async def settle(self) -> None:
        while self.jobs:
            await asyncio.gather(*list(self.jobs))

    # --- webhook side ---------------------------------------------------------------------------

    async def _deliver(self, value: dict) -> None:
        body = {"object": "whatsapp_business_account", "entry": [{"id": "0", "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp", "metadata": {"display_phone_number": "5215500000000",
                                                          "phone_number_id": self.cfg.phone_number_id}, **value}}]}]}
        raw = json.dumps(body, ensure_ascii=False).encode()
        copies = 1 + (self.rng.random() < self.duplicate)
        if self.rng.random() < self.reorder:
            await asyncio.sleep(self.rng.uniform(0.02, 0.15))
        for attempt in range(copies + 3):
            start = time.perf_counter()
            try:
                r = await self.http.post(self.webhook_url, content=raw, headers={
                    "content-type": "application/json", "x-hub-signature-256": sign(self.cfg.app_secret, raw)})
                ok = r.status_code == 200
            except httpx.HTTPError:
                ok = False
            self.posts += 1
            if ok:
                self.ack_ms.append((time.perf_counter() - start) * 1000)
                copies -= 1
                if copies <= 0:
                    return
            else:
                await asyncio.sleep(0.2 * 2 ** attempt)

    async def customer_sends(self, wa_id: str, type_: str, body: dict, name: str = "Cliente", ts: float | None = None):
        ts = ts or time.time()
        wamid = "wamid.sim" + secrets.token_hex(12)
        shown = body.get("body") or body.get("button_reply", {}).get("title") or f"[{type_}]"
        self.chats.setdefault(wa_id, []).append({"id": wamid, "from": "customer", "text": shown, "ts": ts})
        self.last_inbound[wa_id] = ts
        self._bg(self._deliver({"contacts": [{"profile": {"name": name}, "wa_id": wa_id}], "messages": [
            {"from": wa_id, "id": wamid, "timestamp": str(int(ts)), "type": type_, type_: body}]}))
        return wamid

    async def _statuses(self, wa_id: str, msg: dict, category: str) -> None:
        for status in ("sent", "delivered", "read"):
            s = {"id": msg["id"], "status": status, "timestamp": str(int(time.time())), "recipient_id": wa_id}
            if status == "delivered":
                free = False
                if category == "service":
                    self.service_delivered += 1
                    free = self.service_delivered <= self.cfg.free_service_messages
                s["pricing"] = {"billable": not free, "pricing_model": "PMP", "category": category,
                                "type": "free_customer_service" if free else "regular"}
            msg["status"] = status
            await self._deliver({"statuses": [s]})

    # --- Graph API side ------------------------------------------------------------------------

    def graph(self, token: str, phone_id: str, p: dict) -> tuple[int, dict]:
        def err(status, code, msg):
            return status, {"error": {"message": f"(#{code}) {msg}", "type": "OAuthException", "code": code}}

        if token != f"Bearer {self.cfg.access_token}":
            return err(401, 190, "Invalid access token")
        if phone_id != self.cfg.phone_number_id or p.get("messaging_product") != "whatsapp":
            return err(400, 100, "Invalid parameter")
        if p.get("status") == "read":
            for wa_id, chat in self.chats.items():
                if any(m["id"] == p.get("message_id") for m in chat):
                    self.typing[wa_id] = time.time()
            return 200, {"success": True}
        wa_id = p["to"]
        if why := problem(p):
            return err(400, 100, f"Invalid parameter: {why}")
        if p["type"] != "template" and time.time() - self.last_inbound.get(wa_id, 0) > WINDOW_S:
            return err(400, 131047, "Re-engagement message: more than 24 hours have passed")
        msg = {"id": "wamid.sim" + secrets.token_hex(12), "from": "business", "ts": time.time(), "payload": p,
               "status": "accepted"}
        self.chats.setdefault(wa_id, []).append(msg)
        self.typing.pop(wa_id, None)
        self._bg(self._statuses(wa_id, msg, "utility" if p["type"] == "template" else "service"))
        return 200, {"messaging_product": "whatsapp", "contacts": [{"input": wa_id, "wa_id": wa_id}],
                     "messages": [{"id": msg["id"]}]}

    def app(self) -> FastAPI:
        app = FastAPI(title="WhatsApp Cloud API simulator", docs_url=None, redoc_url=None, openapi_url=None)

        @app.post("/{version}/{phone_id}/messages")
        async def messages(version: str, phone_id: str, request: Request, authorization: str = Header("")):
            status, body = self.graph(authorization, phone_id, await request.json())
            return JSONResponse(body, status)

        @app.get("/", response_class=HTMLResponse)
        async def ui():
            return resources.files("mostrador").joinpath("static/phone.html").read_text("utf-8")

        @app.get("/sim/{wa_id}")
        async def chat(wa_id: str):
            return {"messages": self.chats.get(wa_id, []), "typing": time.time() - self.typing.get(wa_id, 0) < 25}

        @app.post("/sim/{wa_id}")
        async def send(wa_id: str, request: Request):
            b = await request.json()
            if "button" in b:
                body = {"type": "button_reply", "button_reply": b["button"]}
                return {"id": await self.customer_sends(wa_id, "interactive", body, b.get("name", "Cliente"))}
            return {"id": await self.customer_sends(wa_id, "text", {"body": b["text"]}, b.get("name", "Cliente"))}

        return app
