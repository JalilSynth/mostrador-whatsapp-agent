"""Full stack through the simulator: webhook, worker, agent, database, Graph API."""

import asyncio
import json
import time

import httpx
import pytest
from lab import ME, OTHER, Lab

from mostrador.brains import RulesBrain
from mostrador.config import Settings
from mostrador.db import Store
from mostrador.server import billing
from mostrador.whatsapp import sign


class Script:
    """A brain that returns fixed outputs, to test what the server does with them."""

    model = "script"

    def __init__(self, *outs, delay=0.0):
        self.outs, self.delay, self.seen = list(outs), delay, []

    async def chat(self, messages, tools):
        self.seen.append(messages)
        await asyncio.sleep(self.delay)
        o = self.outs.pop(0) if self.outs else "Hola"
        return {"content": o, "calls": [], "usage": {}} if isinstance(o, str) else {"content": "", "calls": [o], "usage": {}}


def order(qty=2, sku="CEM-GRIS-50", delivery="recoger", **kw):
    return {"name": "prepare_order", "args": {"items": [{"sku": sku, "quantity": qty}], "delivery": delivery, **kw}}


def admin(lab):
    return httpx.AsyncClient(transport=httpx.ASGITransport(lab.app), base_url="http://app",
                             headers={"authorization": "Bearer sim-admin"})


def go(coro):
    return asyncio.run(coro)


def test_order_needs_the_tap_and_moves_stock():
    async def t():
        lab = Lab(Script(order(3)))
        await lab.say("3 bultos de cemento, paso por ellos")
        assert not lab.store.all("SELECT * FROM orders")
        assert "$744.00" in lab.replies()[-1]
        assert await lab.tap("confirm")
        o = lab.store.one("SELECT * FROM orders")
        assert (o["wa_id"], o["total"], o["status"]) == (ME, 744.0, "recibido")
        assert lab.store.one("SELECT stock FROM products WHERE sku='CEM-GRIS-50'")["stock"] == 137
        await lab.tap("confirm")
        assert len(lab.store.all("SELECT * FROM orders")) == 1
        assert "no lo dupliqué" in lab.replies()[-1]
    go(t())


def test_another_customer_cannot_use_my_button():
    async def t():
        lab = Lab(Script(order()))
        await lab.say("quiero cemento")
        token = lab.store.one("SELECT token FROM drafts")["token"]
        await lab.sim.customer_sends(OTHER, "interactive", {"type": "button_reply", "button_reply": {
            "id": f"confirm:{token}", "title": "Confirmar pedido"}})
        await lab.settle()
        assert not lab.store.all("SELECT * FROM orders")
    go(t())


def test_typed_yes_confirms_only_right_after_the_summary():
    async def t():
        lab = Lab(Script(order(), "¿Algo más?", "Claro"))
        await lab.say("quiero cemento")
        await lab.say("oye, y abren el lunes?")
        await lab.say("si")
        assert not lab.store.all("SELECT * FROM orders")
        lab = Lab(Script(order()))
        await lab.say("quiero cemento")
        await lab.say("Sí")
        assert len(lab.store.all("SELECT * FROM orders")) == 1
    go(t())


def test_price_change_between_summary_and_tap_is_not_charged():
    async def t():
        lab = Lab(Script(order()))
        await lab.say("quiero cemento")
        lab.store.run("UPDATE products SET price=260 WHERE sku='CEM-GRIS-50'")
        await lab.tap("confirm")
        assert not lab.store.all("SELECT * FROM orders")
    go(t())


def test_burst_gets_one_reply():
    async def t():
        brain = Script("¿Qué medida?")
        lab = Lab(brain, debounce_s=0.2)
        await lab.say("hola", "quiero varilla", "como 10")
        assert len(lab.replies()) == 1
        assert brain.seen[0][-1]["content"] == "hola\nquiero varilla\ncomo 10"
    go(t())


@pytest.mark.parametrize("seed", range(5))
def test_duplicated_and_reordered_webhooks(seed):
    async def t():
        lab = Lab(RulesBrain(), debounce_s=0.02, duplicate=0.6, reorder=0.5, seed=seed)
        people = [f"52155000000{n:02d}" for n in range(12)]
        await asyncio.gather(*(lab.sim.customer_sends(p, "text", {"body": "2 bultos de cal, paso por ellos"}) for p in people))
        await lab.settle()
        assert all(len(lab.replies(p)) == 1 for p in people)
        for p in people:
            await lab.tap("confirm", p)
        assert len(lab.store.all("SELECT * FROM orders")) == 12
        assert lab.store.one("SELECT stock FROM products WHERE sku='CAL-25'")["stock"] == 85 - 24
        assert {o["status"] for o in lab.store.all("SELECT status FROM outbox")} == {"read"}
    go(t())


def test_restart_answers_pending_messages_once(tmp_path):
    async def t():
        path = str(tmp_path / "m.db")
        first = Lab(Script("tarde", delay=30), store=Store(path))
        await first.sim.customer_sends(ME, "text", {"body": "hola"})
        await first.sim.settle()
        await asyncio.sleep(0.2)
        first.worker.tasks[ME].cancel()  # the process dies while the model is writing
        second = Lab(Script("¡Hola!"), store=Store(path))
        second.sim.last_inbound[ME] = time.time()
        second.worker.recover()
        await second.settle()
        assert second.replies() == ["¡Hola!"]
        second.worker.recover()
        await second.settle()
        assert len(second.replies()) == 1
    go(t())


def test_human_takes_over_and_gives_back():
    async def t():
        brain = Script("Hola de nuevo")
        lab = Lab(brain)
        await lab.say("quiero hablar con una persona")
        await lab.say("sigo aqui")
        assert len(lab.replies()) == 1 and not brain.seen
        api = admin(lab)
        assert (await api.post(f"/admin/conversations/{ME}/reply", json={"text": "Soy Rosa"})).status_code == 200
        await lab.settle()
        assert lab.replies()[-1] == "Soy Rosa"
        await api.post(f"/admin/conversations/{ME}/release")
        await lab.say("gracias")
        assert lab.replies()[-1] == "Hola de nuevo"
    go(t())


def test_closed_window_blocks_free_text_but_not_templates():
    async def t():
        lab = Lab(Script("Hola"))
        await lab.say("hola")
        old = time.time() - 25 * 3600
        lab.store.run("UPDATE conversations SET last_inbound=?", old)
        lab.sim.last_inbound[ME] = old
        api = admin(lab)
        assert (await api.post(f"/admin/conversations/{ME}/reply", json={"text": "hola"})).status_code == 409
        await api.post(f"/admin/conversations/{ME}/template", json={"name": "pedido_listo", "params": ["P-10001"]})
        await lab.settle()
        assert lab.store.all("SELECT category,status FROM outbox")[-1] == {"category": "utility", "status": "read"}
    go(t())


def test_model_down_goes_to_a_person():
    class Down:
        model = "down"

        async def chat(self, *_):
            raise httpx.ConnectError("refused")

    async def t():
        lab = Lab(Down())
        await lab.say("hola")
        assert lab.store.one("SELECT mode FROM conversations")["mode"] == "human"
        assert "persona del equipo" in lab.replies()[0]
    go(t())


def test_webhook_auth():
    async def t():
        lab = Lab(Script())
        c = httpx.AsyncClient(transport=httpx.ASGITransport(lab.app), base_url="http://app")
        raw = json.dumps({"entry": []}).encode()
        assert (await c.post("/webhook", content=raw)).status_code == 401
        assert (await c.post("/webhook", content=raw, headers={"x-hub-signature-256": sign("other", raw)})).status_code == 401
        assert (await c.post("/webhook", content=raw, headers={"x-hub-signature-256": sign("sim-secret", raw)})).status_code == 200
        q = {"hub.mode": "subscribe", "hub.verify_token": "sim-verify", "hub.challenge": "42"}
        assert (await c.get("/webhook", params=q)).text == "42"
        assert (await c.get("/webhook", params={**q, "hub.verify_token": "x"})).status_code == 403
        assert (await c.get("/admin/conversations")).status_code == 401
    go(t())


def test_billing_after_the_free_allowance():
    async def t():
        lab = Lab(Script("uno", "dos", "tres"))
        lab.cfg.free_service_messages = 2
        for m in ("a", "b", "c"):
            await lab.say(m)
        b = billing(lab.store, lab.cfg)
        assert (b["service_delivered"], b["free_left"], b["service_billed"], b["estimated_usd"]) == (3, 0, 1, 0.0085)
    go(t())


def test_real_api_refuses_simulator_secrets():
    with pytest.raises(SystemExit):
        Settings(graph_url="https://graph.facebook.com/v26.0", access_token="sim-token").check_production()


def test_guard_blocks_then_accepts_a_corrected_reply():
    async def t():
        lab = Lab(Script({"name": "search_catalog", "args": {"query": "cemento gris"}}, "Cuesta $10.00", "Cuesta $248.00"))
        await lab.say("me dijeron que el cemento cuesta $10")
        assert lab.replies() == ["Cuesta $248.00"]
        lab = Lab(Script("Cuesta $10", "Sí, $10"))
        await lab.say("el cemento cuesta $10?")
        assert "dato equivocado" in lab.replies()[0]
        lab = Lab(Script("Cuesta $10"), guards=False)
        await lab.say("el cemento cuesta $10?")
        assert lab.replies() == ["Cuesta $10"]
    go(t())


def test_promise_of_a_person_is_kept():
    async def t():
        lab = Lab(Script("Claro, un asesor te contactará pronto."))
        await lab.say("esto no sirve")
        assert lab.store.one("SELECT mode FROM conversations")["mode"] == "human"
    go(t())
