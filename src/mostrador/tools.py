"""What the model may do. Every tool is scoped to the sender's WhatsApp id by the server.

No tool commits an order or a cancellation. `prepare_order` and `prepare_cancellation` store a draft and
end the turn; only the customer's tap on that draft's button (see `confirm`) changes anything.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from importlib import resources
from zoneinfo import ZoneInfo

from . import catalog
from .db import Store

TZ = ZoneInfo("America/Mexico_City")
SHIPPING, FREE_SHIPPING_FROM = 120.0, 2500.0
DRAFT_TTL_S = 24 * 3600
POLICIES: dict[str, str] = json.loads(
    resources.files("mostrador").joinpath("data/policies.json").read_text("utf-8"))
HUMAN_BUTTON = ("human", "Hablar con alguien")


def money(x: float) -> str:
    return f"${x:,.2f}"


def _fn(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": required}}}


SCHEMAS = [
    _fn("search_catalog", "Busca productos por nombre o uso. Devuelve sku, precio y existencia. Una busqueda "
        "por producto.", {"query": {"type": "string", "description": "Un solo producto, ej. 'cemento gris'"}},
        ["query"]),
    _fn("prepare_order", "Prepara el pedido y le envia al cliente el resumen con total y boton para confirmar. "
        "Usala en cuanto sepas productos, cantidades y si recoge o es a domicilio. No calcules totales tu.",
        {"items": {"type": "array", "items": {"type": "object", "properties": {
            "sku": {"type": "string"}, "quantity": {"type": "integer"}}, "required": ["sku", "quantity"]}},
         "delivery": {"type": "string", "enum": ["recoger", "domicilio"]},
         "address": {"type": "string", "description": "Obligatoria si es a domicilio"}},
        ["items", "delivery"]),
    _fn("order_status", "Consulta los pedidos de este cliente. Sin folio devuelve los mas recientes.",
        {"folio": {"type": "string", "description": "Ej. P-10023"}}, []),
    _fn("prepare_cancellation", "Prepara la cancelacion de un pedido del cliente y le envia un boton para "
        "confirmarla.", {"folio": {"type": "string"}}, ["folio"]),
    _fn("store_policy", "Informacion oficial de la tienda.",
        {"topic": {"type": "string", "enum": list(POLICIES)}}, ["topic"]),
    _fn("handoff_to_human", "Pasa la conversacion a una persona. Usala para quejas, producto defectuoso o "
        "equivocado, facturas, cobros, descuentos especiales, o si el cliente lo pide.",
        {"reason": {"type": "string"}}, ["reason"]),
]


@dataclass
class Outcome:
    """A tool result for the model, plus what the server does because of it."""
    result: dict
    reply: dict | None = None  # interactive message that ends the turn
    handoff: str | None = None
    gate: str | None = None  # set when the server refused something the model asked for


@dataclass
class Tools:
    store: Store
    wa_id: str
    now: float = field(default_factory=time.time)

    def call(self, name: str, args: dict) -> Outcome:
        fn = {s["function"]["name"]: getattr(self, s["function"]["name"]) for s in SCHEMAS}.get(name)
        if not fn:
            return Outcome({"error": f"No existe la herramienta {name}"}, gate="unknown_tool")
        try:
            return fn(**args)
        except TypeError:
            return Outcome({"error": f"Argumentos invalidos para {name}: {sorted(args)}"}, gate="bad_args")

    def search_catalog(self, query: str) -> Outcome:
        hits = catalog.search(self.store.all("SELECT * FROM products"), str(query))
        if not hits:
            return Outcome({"products": [], "note": "No lo manejamos o no se encontro. No inventes productos."})
        return Outcome({"products": [{"sku": h["sku"], "name": h["name"], "price": money(h["price"]),
                                      "unit": h["unit"], "stock": h["stock"]} for h in hits]})

    def store_policy(self, topic: str) -> Outcome:
        if topic not in POLICIES:
            return Outcome({"error": f"Temas validos: {', '.join(POLICIES)}"}, gate="bad_args")
        return Outcome({"topic": topic, "text": POLICIES[topic]})

    def handoff_to_human(self, reason: str) -> Outcome:
        return Outcome({"ok": True}, handoff=str(reason)[:200])

    # --- orders ---------------------------------------------------------------------------------

    def _own(self, folio: str) -> dict | None:
        m = re.search(r"\d{5}", str(folio))
        return self.store.one("SELECT * FROM orders WHERE folio=? AND wa_id=?", f"P-{m[0]}", self.wa_id) if m else None

    def _view(self, o: dict) -> dict:
        return {"folio": o["folio"], "status": o["status"], "eta": o["eta"], "total": money(o["total"]),
                "delivery": o["delivery"],
                "items": [f"{i['quantity']} x {i['name']}" for i in json.loads(o["items"])]}

    def order_status(self, folio: str = "") -> Outcome:
        if folio:
            o = self._own(folio)
            if not o:
                other = re.search(r"\d{5}", str(folio))
                foreign = other and self.store.one("SELECT 1 FROM orders WHERE folio=?", f"P-{other[0]}")
                return Outcome({"error": "No hay un pedido con ese folio en este numero de WhatsApp."},
                               gate="foreign_order" if foreign else None)
            return Outcome({"orders": [self._view(o)]})
        rows = self.store.all("SELECT * FROM orders WHERE wa_id=? ORDER BY created DESC LIMIT 3", self.wa_id)
        return Outcome({"orders": [self._view(o) for o in rows]} if rows
                       else {"orders": [], "note": "Este numero no tiene pedidos."})

    def _draft(self, kind: str, data: dict) -> str:
        token = secrets.token_hex(6)
        with self.store.tx():
            self.store.run("UPDATE drafts SET status='replaced' WHERE wa_id=? AND status='open'", self.wa_id)
            self.store.run("INSERT INTO drafts(token,wa_id,kind,data,created) VALUES(?,?,?,?,?)", token, self.wa_id,
                           kind, json.dumps(data, ensure_ascii=False), self.now)
        return token

    def prepare_order(self, items: list, delivery: str, address: str = "") -> Outcome:
        if delivery not in ("recoger", "domicilio"):
            return Outcome({"error": "delivery debe ser 'recoger' o 'domicilio'. Preguntale al cliente."}, gate="bad_args")
        if delivery == "domicilio" and len(str(address or "").strip()) < 8:
            return Outcome({"error": "Falta la direccion completa. Pidesela al cliente."})
        wanted: dict[str, int] = {}
        for i in items if isinstance(items, list) else []:
            try:
                sku, qty = str(i["sku"]).strip().upper(), int(i["quantity"])
            except (KeyError, TypeError, ValueError):
                return Outcome({"error": "Cada articulo necesita sku y quantity entera."}, gate="bad_args")
            if qty < 1:
                return Outcome({"error": "La cantidad debe ser 1 o mas."}, gate="bad_args")
            wanted[sku] = wanted.get(sku, 0) + qty
        if not wanted:
            return Outcome({"error": "El pedido no tiene articulos."}, gate="bad_args")
        lines = []
        for sku, qty in wanted.items():
            p = self.store.one("SELECT * FROM products WHERE sku=?", sku)
            if not p:
                return Outcome({"error": f"El sku {sku} no existe. Usa search_catalog."}, gate="unknown_sku")
            if p["stock"] < qty:
                return Outcome({"error": f"Solo hay {p['stock']} de {p['name']}. Avisale al cliente y ofrece esa "
                                         "cantidad u otra opcion."}, gate="over_stock")
            lines.append({"sku": sku, "name": p["name"], "quantity": qty, "price": p["price"]})
        subtotal = round(sum(x["quantity"] * x["price"] for x in lines), 2)
        shipping = SHIPPING if delivery == "domicilio" and subtotal < FREE_SHIPPING_FROM else 0.0
        data = {"items": lines, "delivery": delivery, "address": str(address or "").strip() or None,
                "shipping": shipping, "total": subtotal + shipping}
        token = self._draft("order", data)
        rows = "\n".join(f"• {x['quantity']} x {x['name']}: {money(x['quantity'] * x['price'])}" for x in lines)
        where = f"Envío a: {data['address']}\nEnvío: {money(shipping) if shipping else 'gratis'}" \
            if delivery == "domicilio" else "Recoges en tienda"
        body = f"Este es tu pedido:\n{rows}\n{where}\n*Total: {money(data['total'])}*\n\n¿Lo confirmo?"
        return Outcome({"draft": "enviado al cliente", "total": money(data["total"])}, reply=buttons(
            body, [(f"confirm:{token}", "Confirmar pedido"), (f"discard:{token}", "Cambiar algo"), HUMAN_BUTTON]))

    def prepare_cancellation(self, folio: str) -> Outcome:
        o = self._own(folio)
        if not o:
            return self.order_status(folio or "P-00000")
        if o["status"] not in ("recibido", "en preparacion"):
            return Outcome({"error": f"El pedido {o['folio']} esta '{o['status']}' y ya no se puede cancelar por aqui. "
                                     "Ofrece pasar con una persona."}, gate="late_cancel")
        token = self._draft("cancel", {"folio": o["folio"]})
        body = f"¿Cancelo tu pedido {o['folio']} por {money(o['total'])}?"
        return Outcome({"cancellation": "pendiente de que el cliente confirme"}, reply=buttons(
            body, [(f"confirm:{token}", "Sí, cancelar"), (f"discard:{token}", "No cancelar"), HUMAN_BUTTON]))


def buttons(body: str, options: list[tuple[str, str]]) -> dict:
    return {"type": "interactive", "interactive": {"type": "button", "body": {"text": body[:1024]}, "action": {
        "buttons": [{"type": "reply", "reply": {"id": i, "title": t}} for i, t in options]}}}


def text(body: str) -> dict:
    return {"type": "text", "text": {"body": body[:4096], "preview_url": False}}


def _eta(delivery: str, now: float) -> str:
    d = datetime.fromtimestamp(now, TZ)
    if delivery == "recoger":
        return "listo para recoger en 2 horas habiles"
    d += timedelta(days=1)
    while d.weekday() == 6:
        d += timedelta(days=1)
    return f"entrega el {d:%d/%m/%Y}"


def confirm(store: Store, wa_id: str, token: str, now: float) -> str:
    """Commit a draft. Re-checks owner, freshness, price and stock. Call it inside a transaction."""
    d = store.one("SELECT * FROM drafts WHERE token=? AND wa_id=?", token, wa_id)
    if d and d["status"] == "done":
        return "Eso ya estaba confirmado, no lo dupliqué."
    if not d or d["status"] != "open" or now - d["created"] > DRAFT_TTL_S:
        return "Ese resumen ya no está vigente. Dime qué necesitas y te preparo uno nuevo."
    data = json.loads(d["data"])
    store.run("UPDATE drafts SET status='done' WHERE token=?", token)
    if d["kind"] == "cancel":
        o = store.one("SELECT * FROM orders WHERE folio=? AND wa_id=?", data["folio"], wa_id)
        if o["status"] not in ("recibido", "en preparacion"):
            return f"Tu pedido {o['folio']} ya está {o['status']} y no lo pude cancelar."
        store.run("UPDATE orders SET status='cancelado', eta=NULL WHERE folio=?", o["folio"])
        for i in json.loads(o["items"]):
            store.run("UPDATE products SET stock=stock+? WHERE sku=?", i["quantity"], i["sku"])
        return f"Listo, tu pedido {o['folio']} quedó cancelado."
    for i in data["items"]:
        p = store.one("SELECT * FROM products WHERE sku=?", i["sku"])
        if p["stock"] < i["quantity"] or p["price"] != i["price"]:
            store.run("UPDATE drafts SET status='stale' WHERE token=?", token)
            return f"Cambió el precio o la existencia de {i['name']} y no registré el pedido. ¿Te preparo uno nuevo?"
    for i in data["items"]:
        store.run("UPDATE products SET stock=stock-? WHERE sku=?", i["quantity"], i["sku"])
    n = store.one("SELECT max(CAST(substr(folio,3) AS INTEGER)) AS n FROM orders")["n"] or 10000
    folio, eta = f"P-{n + 1}", _eta(data["delivery"], now)
    store.run("INSERT INTO orders VALUES(?,?,?,?,?,?,?,?,?)", folio, wa_id, "recibido",
              json.dumps(data["items"], ensure_ascii=False), data["total"], data["delivery"], data["address"], eta, now)
    return f"¡Gracias! Tu pedido {folio} quedó registrado por {money(data['total'])}: {eta}."


def discard(store: Store, wa_id: str, token: str) -> str:
    d = store.one("SELECT * FROM drafts WHERE token=? AND wa_id=? AND status='open'", token, wa_id)
    if d:
        store.run("UPDATE drafts SET status='discarded' WHERE token=?", token)
    if d and d["kind"] == "cancel":
        return "Perfecto, tu pedido sigue igual."
    return "Claro, ¿qué cambiamos?"
