"""Webhook receiver, per-conversation worker and operator console."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime
from importlib import resources

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from .agent import HANDOFF_TEXT, Agent, Result
from .brains import LLMBrain, RulesBrain
from .catalog import fold
from .config import Settings
from .db import Store
from .tools import HUMAN_BUTTON, TZ, buttons, confirm, discard, text
from .trace import Tracer
from .whatsapp import WINDOW_CLOSED, WINDOW_S, SendError, WhatsApp, parse, template, verify

log = logging.getLogger("mostrador")
YES = re.compile(r"(si|ok|va|dale|claro|confirmo|confirmar|si,? confirmo|si,? por favor|confirmalo|si,? confirmalo)[.! ]*")
NO_MEDIA = "Por ahora solo puedo leer texto. ¿Me lo escribes, o te paso con alguien del equipo?"
RANK = {"queued": 0, "accepted": 1, "sent": 2, "delivered": 3, "read": 4}


class Worker:
    """Runs one task per conversation, so messages from a customer are handled in order, one turn at a time."""

    def __init__(self, cfg: Settings, store: Store, brain, wa: WhatsApp, max_wait_s: float = 10):
        self.cfg, self.store, self.wa, self.max_wait_s = cfg, store, wa, max_wait_s
        self.agent, self.tracer = Agent(store, brain, cfg.guards), Tracer(store)
        self.tasks: dict[str, asyncio.Task] = {}
        self.last_seen: dict[str, float] = {}
        self.sending: dict[str, asyncio.Lock] = {}

    def poke(self, wa_id: str) -> None:
        self.last_seen[wa_id] = time.monotonic()
        if wa_id not in self.tasks:
            self.tasks[wa_id] = asyncio.create_task(self._run(wa_id))

    def recover(self) -> None:
        """After a restart, pick up unanswered messages and unsent replies."""
        for r in self.store.all("SELECT wa_id FROM inbox WHERE status='pending' UNION "
                                "SELECT wa_id FROM outbox WHERE status='queued'"):
            self.poke(r["wa_id"])

    async def idle(self) -> None:
        while self.tasks:
            await asyncio.gather(*self.tasks.values())

    async def _run(self, wa_id: str) -> None:
        try:
            await self.flush(wa_id)
            while self.store.pending(wa_id):
                start = time.monotonic()
                while (quiet := time.monotonic() - self.last_seen[wa_id]) < self.cfg.debounce_s \
                        and time.monotonic() - start < self.max_wait_s:
                    await asyncio.sleep(self.cfg.debounce_s - quiet)
                await self.process(wa_id)
                await self.flush(wa_id)
        except Exception:
            log.exception("worker failed for a conversation; its messages stay pending")
        finally:
            del self.tasks[wa_id]  # no await since the last pending() check, so no message is missed

    async def process(self, wa_id: str) -> None:
        batch = self.store.pending(wa_id)
        conv = self.store.one("SELECT * FROM conversations WHERE wa_id=?", wa_id)
        said, taps, media = [], [], False
        for m in batch:
            body = json.loads(m["body"])
            if m["type"] == "text":
                said.append(body["body"])
            elif m["type"] == "interactive":
                taps.append(body.get("button_reply") or body.get("list_reply") or {"id": "", "title": ""})
            elif m["type"] == "location":
                said.append(f"Mi ubicación: {body.get('address') or body.get('name') or 'pin en el mapa'}")
            elif m["type"] not in ("reaction", "unsupported", "system"):
                media = True
        words = "\n".join(said)
        idem = hashlib.sha256("".join(m["wamid"] for m in batch).encode()).hexdigest()[:24]

        if conv["mode"] == "human":
            note = [words] if words else []
            note += [f"[tocó: {t['title']}]" for t in taps] + (["[archivo adjunto]"] if media else [])
            self._commit(wa_id, batch, idem, Result(rows=[("user", n) for n in note]))
            return
        await self.wa.typing(batch[-1]["wamid"])
        if not taps and words and YES.fullmatch(fold(words).strip()):
            taps, words = self._typed_yes(wa_id, words)
        for tap in taps:
            self._tap(wa_id, tap, idem, batch)
        if taps and not words:
            return
        batch = [m for m in batch if not taps or m["type"] != "interactive"]
        if not words:
            res = Result()
            if media:
                res = Result(rows=[("user", "[archivo adjunto]"), ("event", NO_MEDIA)],
                             replies=[buttons(NO_MEDIA, [HUMAN_BUTTON])])
            self._commit(wa_id, batch, idem + "t", res)
            return
        if self.store.one("SELECT mode FROM conversations WHERE wa_id=?", wa_id)["mode"] == "human":
            self._commit(wa_id, batch, idem + "t", Result(rows=[("user", words)]))
            return
        with self.tracer.turn(wa_id, **{"mostrador.messages_in": len(batch), "input": words}) as t:
            try:
                res = await self.agent.turn(wa_id, words, t)
            except (httpx.HTTPError, KeyError, ValueError) as e:
                log.warning("model call failed: %s", type(e).__name__)
                res = Result(rows=[("user", words), ("event", HANDOFF_TEXT)], replies=[text(HANDOFF_TEXT)],
                             handoff="Falla del modelo", problems=["model_error"])
            t.spans[0]["attrs"].update({"output": [_shown(r) for r in res.replies], "mostrador.problems": res.problems,
                                        "mostrador.handoff": res.handoff or ""})
        self._commit(wa_id, batch, idem + "t", res)

    def _typed_yes(self, wa_id: str, words: str) -> tuple[list[dict], str]:
        """A plain "sí" right after an order summary counts as a tap on its confirm button."""
        last = self.store.one("SELECT role,content FROM transcript WHERE wa_id=? ORDER BY id DESC LIMIT 1", wa_id)
        d = self.store.one("SELECT token FROM drafts WHERE wa_id=? AND status='open'", wa_id)
        if d and last and last["role"] == "event" and last["content"].startswith(("Este es tu pedido", "¿Cancelo tu")):
            return [{"id": f"confirm:{d['token']}", "title": words}], ""
        return [], words

    def _tap(self, wa_id: str, tap: dict, idem: str, batch: list[dict]) -> None:
        action, _, token = tap["id"].partition(":")
        taps_only = [m for m in batch if m["type"] == "interactive"] or batch
        with self.store.tx():  # the order and the reply that announces it commit together
            res = Result(rows=[("user", tap["title"])])
            if action == "confirm":
                answer = confirm(self.store, wa_id, token, time.time())
            elif action == "discard":
                answer = discard(self.store, wa_id, token)
            elif action == "human":
                answer, res.handoff = HANDOFF_TEXT, "El cliente pidió una persona"
            else:
                answer = "Esa opción ya no está disponible. ¿Qué necesitas?"
            res.replies.append(text(answer))
            res.rows.append(("event", answer))
            self._commit(wa_id, taps_only, f"{idem}:{tap['id']}", res)

    def _commit(self, wa_id: str, batch: list[dict], idem: str, res: Result) -> None:
        with self.store.tx():
            for role, content in res.rows:
                self.store.log(wa_id, role, content)
            for n, payload in enumerate(res.replies):
                self.store.queue(f"{idem}:{n}", wa_id, payload)
            for m in batch:
                self.store.run("UPDATE inbox SET status='done' WHERE wamid=?", m["wamid"])
            if res.handoff:
                self.store.set_mode(wa_id, "human", res.handoff)

    async def flush(self, wa_id: str) -> None:
        """Send queued replies in order. The lock keeps an operator's reply from racing the bot's."""
        async with self.sending.setdefault(wa_id, asyncio.Lock()):
            for o in self.store.all("SELECT * FROM outbox WHERE wa_id=? AND status='queued' ORDER BY id", wa_id):
                payload = json.loads(o["payload"])
                try:
                    if payload["type"] != "template" and not self.window_open(wa_id):
                        raise SendError(WINDOW_CLOSED, "24-hour customer service window is closed")
                    wamid = await self.wa.send(wa_id, payload)
                    self.store.run("UPDATE outbox SET status='accepted', wamid=? WHERE id=?", wamid, o["id"])
                except (SendError, httpx.HTTPError) as e:
                    log.warning("send failed: %s", e)
                    self.store.run("UPDATE outbox SET status='failed', error=? WHERE id=?", str(e)[:300], o["id"])

    def window_open(self, wa_id: str) -> bool:
        c = self.store.one("SELECT last_inbound FROM conversations WHERE wa_id=?", wa_id)
        return bool(c and c["last_inbound"] and time.time() - c["last_inbound"] < WINDOW_S)


def _shown(payload: dict) -> str:
    return payload["text"]["body"] if payload["type"] == "text" else payload["interactive"]["body"]["text"]


def record_status(store: Store, s: dict) -> None:
    """Apply a delivery status. They can arrive repeated and out of order, so it only moves forward."""
    o = store.one("SELECT * FROM outbox WHERE wamid=?", s["id"])
    if not o:
        return
    if s["status"] == "failed":
        errors = s.get("errors") or [{}]
        store.run("UPDATE outbox SET status='failed', error=? WHERE id=?",
                  f"{errors[0].get('code')}: {errors[0].get('title', '')}", o["id"])
    elif RANK.get(s["status"], 0) > RANK.get(o["status"], 0):
        store.run("UPDATE outbox SET status=? WHERE id=?", s["status"], o["id"])
    if p := s.get("pricing"):
        store.run("UPDATE outbox SET category=?, billable=? WHERE id=?", p.get("category"),
                  int(p.get("type") == "regular"), o["id"])


def billing(store: Store, cfg: Settings, now: float | None = None) -> dict:
    month = datetime.fromtimestamp(now or time.time(), TZ).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    rows = store.all("SELECT category, sum(billable) AS billed, count(*) AS n FROM outbox WHERE created>=? AND "
                     "status IN ('delivered','read') GROUP BY category", month.timestamp())
    service = next((r["n"] for r in rows if r["category"] == "service"), 0)
    return {"month": f"{month:%Y-%m}", "service_delivered": service, "free_allowance": cfg.free_service_messages,
            "free_left": max(0, cfg.free_service_messages - service),
            "service_billed": sum(r["billed"] or 0 for r in rows if r["category"] == "service"),
            "estimated_usd": round(max(0, service - cfg.free_service_messages) * cfg.service_rate_usd, 4)}


def make_brain(cfg: Settings):
    return RulesBrain() if cfg.brain == "rules" else LLMBrain(cfg.llm_url, cfg.llm_model, cfg.llm_key)


def create_app(cfg: Settings, store: Store | None = None, brain=None, wa: WhatsApp | None = None) -> FastAPI:
    cfg.check_production()
    store = store or Store(cfg.db_path)
    worker = Worker(cfg, store, brain or make_brain(cfg),
                    wa or WhatsApp(cfg.graph_url, cfg.phone_number_id, cfg.access_token))

    @asynccontextmanager
    async def lifespan(_app):
        worker.recover()
        yield

    app = FastAPI(title="Mostrador", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.worker, app.state.store = worker, store

    def admin(authorization: str = Header("")):
        if not secrets.compare_digest(authorization.encode(), f"Bearer {cfg.admin_token}".encode()):
            raise HTTPException(401)

    @app.get("/webhook")
    async def subscribe(request: Request):
        q = request.query_params
        if q.get("hub.mode") == "subscribe" and secrets.compare_digest(
                q.get("hub.verify_token", "").encode(), cfg.verify_token.encode()):
            return Response(q.get("hub.challenge", ""), media_type="text/plain")
        raise HTTPException(403)

    @app.post("/webhook")
    async def receive(request: Request):
        raw = await request.body()
        if not verify(cfg.app_secret, raw, request.headers.get("x-hub-signature-256")):
            raise HTTPException(401)
        messages, statuses = parse(json.loads(raw))
        fresh = {m["wa_id"] for m in messages if m["number"] == cfg.phone_number_id
                 and store.add_inbound(m["id"], m["wa_id"], m["name"], m["ts"], m["type"], m["body"])}
        for s in statuses:
            record_status(store, s)
        for wa_id in fresh:
            worker.poke(wa_id)
        return {"ok": True}  # the model runs later: Meta only needs to know the message is stored

    @app.get("/healthz")
    async def health():
        return {"ok": True, "brain": worker.agent.brain.model}

    @app.get("/console", response_class=HTMLResponse)
    async def console():
        return resources.files("mostrador").joinpath("static/console.html").read_text("utf-8")

    @app.get("/admin/conversations", dependencies=[Depends(admin)])
    async def conversations():
        return store.all("SELECT c.*, (SELECT content FROM transcript t WHERE t.wa_id=c.wa_id AND role!='tool' "
                         "ORDER BY id DESC LIMIT 1) AS last FROM conversations c ORDER BY mode='human' DESC, updated DESC")

    @app.get("/admin/conversations/{wa_id}", dependencies=[Depends(admin)])
    async def conversation(wa_id: str):
        return {"conversation": store.one("SELECT * FROM conversations WHERE wa_id=?", wa_id),
                "window_open": worker.window_open(wa_id),
                "transcript": store.all("SELECT role,content,ts FROM transcript WHERE wa_id=? ORDER BY id", wa_id),
                "orders": store.all("SELECT * FROM orders WHERE wa_id=? ORDER BY created DESC", wa_id),
                "spans": store.all("SELECT * FROM spans WHERE wa_id=? ORDER BY id DESC LIMIT 60", wa_id)[::-1]}

    @app.post("/admin/conversations/{wa_id}/reply", dependencies=[Depends(admin)])
    async def human_reply(wa_id: str, request: Request):
        body = (await request.json()).get("text", "").strip()
        if not body:
            raise HTTPException(422, "Empty message")
        if not worker.window_open(wa_id):
            raise HTTPException(409, "The 24-hour window is closed. Send a template instead.")
        with store.tx():
            store.set_mode(wa_id, "human", "Atendido por una persona")
            store.log(wa_id, "human", body)
            store.queue(f"human:{secrets.token_hex(8)}", wa_id, text(body))
        await worker.flush(wa_id)
        return {"ok": True}

    @app.post("/admin/conversations/{wa_id}/template", dependencies=[Depends(admin)])
    async def send_template(wa_id: str, request: Request):
        b = await request.json()
        with store.tx():
            store.log(wa_id, "human", f"[plantilla {b['name']}] {' | '.join(b.get('params', []))}")
            store.queue(f"tpl:{secrets.token_hex(8)}", wa_id, template(b["name"], b.get("params", [])))
        await worker.flush(wa_id)
        return {"ok": True}

    @app.post("/admin/conversations/{wa_id}/release", dependencies=[Depends(admin)])
    async def release(wa_id: str):
        store.set_mode(wa_id, "bot")
        return {"ok": True}

    @app.get("/admin/billing", dependencies=[Depends(admin)])
    async def bill():
        return billing(store, cfg)

    return app
