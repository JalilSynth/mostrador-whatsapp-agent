"""WhatsApp Cloud API: signature check, webhook parsing and sending."""

from __future__ import annotations

import asyncio
import hashlib
import hmac

import httpx

RETRY_CODES = {130429, 131056}  # throughput limit, pair rate limit
WINDOW_CLOSED = 131047
WINDOW_S = 24 * 3600


def sign(secret: str, raw: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def verify(secret: str, raw: bytes, header: str | None) -> bool:
    return bool(header) and hmac.compare_digest(sign(secret, raw).encode(), header.encode())


def parse(payload: dict) -> tuple[list[dict], list[dict]]:
    """Flatten a webhook into inbound messages and status updates. One POST can carry many of each."""
    messages, statuses = [], []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            if change.get("field") != "messages":
                continue
            v = change.get("value", {})
            number = v.get("metadata", {}).get("phone_number_id")
            names = {c.get("wa_id"): c.get("profile", {}).get("name", "") for c in v.get("contacts", [])}
            for m in v.get("messages", []):
                messages.append({"id": m["id"], "wa_id": m["from"], "ts": float(m["timestamp"]), "type": m["type"],
                                 "name": names.get(m["from"], ""), "body": m.get(m["type"], {}), "number": number})
            statuses += v.get("statuses", [])
    return messages, statuses


class SendError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


class WhatsApp:
    def __init__(self, graph_url: str, phone_number_id: str, token: str, transport=None, backoff: float = 1.0):
        self.path, self.backoff = f"{graph_url.rstrip('/')}/{phone_number_id}/messages", backoff
        self.http = httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=20, transport=transport)

    async def _post(self, body: dict) -> dict:
        r = await self.http.post(self.path, json={"messaging_product": "whatsapp", **body})
        if r.status_code >= 400:
            try:
                e = r.json()["error"]
            except (ValueError, KeyError):
                e = {}
            raise SendError(e.get("code", r.status_code), e.get("message", r.text[:200]))
        return r.json()

    async def send(self, to: str, payload: dict, tries: int = 4) -> str:
        """Send and return the wamid. Retries rate limits and server errors with exponential backoff."""
        for n in range(tries):
            try:
                d = await self._post({"recipient_type": "individual", "to": to, **payload})
                return d["messages"][0]["id"]
            except SendError as e:
                if n == tries - 1 or not (e.code in RETRY_CODES or 500 <= e.code < 600):
                    raise
            except httpx.ConnectError:
                if n == tries - 1:
                    raise
            await asyncio.sleep(self.backoff * 2 ** n)
        raise AssertionError("unreachable")

    async def typing(self, wamid: str) -> None:
        """Mark as read and show the typing indicator. Cosmetic, so failures are ignored."""
        try:
            await self._post({"status": "read", "message_id": wamid, "typing_indicator": {"type": "text"}})
        except (SendError, httpx.HTTPError):
            pass


def template(name: str, params: list[str], lang: str = "es_MX") -> dict:
    return {"type": "template", "template": {"name": name, "language": {"code": lang}, "components": [
        {"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}]}}
