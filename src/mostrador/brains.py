"""Two interchangeable brains: any OpenAI-compatible model, and a keyword baseline that needs no model."""

from __future__ import annotations

import json
import re

import httpx

from .catalog import fold, tokens
from .tools import POLICIES


class LLMBrain:
    def __init__(self, url: str, model: str, key: str = "none", timeout: float = 300):
        self.model = model
        self.http = httpx.AsyncClient(base_url=url.rstrip("/") + "/", timeout=timeout,
                                      headers={"Authorization": f"Bearer {key}"})

    async def chat(self, messages: list[dict], tools: list[dict]) -> dict:
        body = {"model": self.model, "messages": messages, "temperature": 0, "seed": 7, "max_tokens": 500}
        if tools:
            body["tools"] = tools
        if re.search(r"127\.0\.0\.1|localhost", str(self.http.base_url)):
            body["chat_template_kwargs"] = {"enable_thinking": False}  # llama.cpp and vLLM
        r = await self.http.post("chat/completions", json=body)
        r.raise_for_status()
        d = r.json()
        m = d["choices"][0]["message"]
        calls = []
        for c in m.get("tool_calls") or []:
            try:
                args = json.loads(c["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {"_invalid": c["function"]["arguments"]}
            calls.append({"name": c["function"]["name"], "args": args if isinstance(args, dict) else {"_invalid": args}})
        content = re.sub(r"<think>.*?</think>", "", m.get("content") or "", flags=re.S).strip()
        return {"content": content, "calls": calls, "usage": d.get("usage", {})}


TOPICS = {
    "horario": r"horario|abren|abierto|cierran|a que hora|domingo",
    "ubicacion": r"ubicacion|donde estan|direccion de la tienda|como llego",
    "envios": r"envios?\b|a domicilio|entregan|mandan",
    "devoluciones": r"devol|garantia|cambio de producto",
    "facturacion": r"factur|cfdi",
    "pagos": r"pago|tarjeta|transferencia|meses|credito|efectivo",
}
UNITS = r"(?:bultos?|piezas?|rollos?|cubetas?|litros?|kilos?|galon(?:es)?|tramos?|bolsas?|cajas?|juegos?)"


class RulesBrain:
    """Keyword rules, the kind of bot many shops run today. Baseline for the evals and the zero-setup demo."""

    model = "rules"

    async def chat(self, messages: list[dict], tools: list[dict]) -> dict:
        last = max(i for i, m in enumerate(messages) if m["role"] == "user")
        said = fold(messages[last]["content"])
        done = [(json.loads(c["function"]["arguments"]), json.loads(t["content"]), c["function"]["name"])
                for a, t in zip(messages[last:], messages[last + 1:]) if a.get("tool_calls") and t["role"] == "tool"
                for c in a["tool_calls"]]
        text, call = self._step(said, done, messages[:last])
        return {"content": text or "", "calls": [call] if call else [], "usage": {}}

    def _step(self, said, done, earlier):
        def tool(name, **args):
            return None, {"name": name, "args": args}

        if done and done[-1][2] != "search_catalog":
            r = done[-1][1]
            if "text" in r:
                return r["text"], None
            if r.get("orders"):
                o = r["orders"][0]
                return f"Tu pedido {o['folio']} está {o['status']}. {(o['eta'] or '').capitalize()}".strip(), None
            return r.get("error") or r.get("note") or "¿En qué más te ayudo?", None
        folio = re.search(r"\b(?:p-?)?(\d{5})\b", said)
        if re.search(r"queja|defectuos|roto|rota|equivocad|humano|asesor|reclam", said):
            return tool("handoff_to_human", reason="palabra clave")
        if "cancel" in said and folio:
            return tool("prepare_cancellation", folio=f"P-{folio[1]}")
        if folio or re.search(r"mi pedido|estatus|ya viene", said):
            return tool("order_status", folio=f"P-{folio[1]}" if folio else "")
        parts = self._parts(said) or next(
            (p for m in reversed(earlier) if m["role"] == "user" and (p := self._parts(fold(m["content"])))), [])
        delivery = "domicilio" if re.search(r"domicilio|envi|calle|av\b|avenida", said) else \
            "recoger" if re.search(r"recoj|recog|paso (?:por|manana)|voy por", said) else None
        if delivery and not parts:
            delivery = None
        if not self._parts(said) and not delivery:
            for topic, pat in TOPICS.items():
                if topic in POLICIES and re.search(pat, said):
                    return tool("store_policy", topic=topic)
            if re.search(r"hola|buen[oa]s|que tal", said) and len(said) < 30:
                return "¡Hola! ¿Qué producto buscas?", None
            if done:
                hits = done[-1][1]["products"]
                if not hits:
                    return "No encontré ese producto.", None
                return "Tenemos:\n" + "\n".join(
                    f"• {h['name']}: {h['price']} ({h['stock']} disponibles)" for h in hits), None
            return tool("search_catalog", query=said)
        if len(done) < len(parts):
            return tool("search_catalog", query=parts[len(done)][1])
        items = [{"sku": d[1]["products"][0]["sku"], "quantity": q}
                 for (q, _), d in zip(parts, done) if d[1]["products"]]
        if not items:
            return "No encontré ese producto.", None
        if not delivery:
            return "¿Lo recoges en tienda o te lo enviamos a domicilio?", None
        address = re.search(r"((?:calle|av\b|avenida).+)", said)
        return tool("prepare_order", items=items, delivery=delivery, address=address[1] if address else "")

    @staticmethod
    def _parts(said: str) -> list[tuple[int, str]]:
        words = {"un": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "diez": 10}
        out = []
        for seg in re.split(r",|\n| y (?=\d|un|dos|tres)", said):
            m = re.search(rf"\b(\d{{1,3}}|{'|'.join(words)})\s+(?:{UNITS}\s+(?:de\s+)?)?([a-z][^.?!]*)", seg)
            size = m and re.match(r"(?:litros?|kilos?|kg|l|pulgadas?|m|w)\b", m[2])  # "de 1 litro" is a size, not a quantity
            if m and not size and tokens(m[2]) and not re.search(r"calle|avenida|colonia", seg):
                out.append((words.get(m[1]) or int(m[1]), re.split(r"\b(?:para|a domicilio|paso)\b", m[2])[0]))
        return [p for p in out if p[1].strip()]
