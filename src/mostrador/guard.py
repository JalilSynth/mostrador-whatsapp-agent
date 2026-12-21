"""Checks on the model's text before a customer sees it.

They cover what costs a shop money when a model gets it wrong: prices, discounts, order folios, and saying
something was done when it was not. Each check compares the reply with facts the tools returned.
"""

from __future__ import annotations

import json
import re

from .catalog import fold

AMOUNT = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*(?:pesos|mxn)\b", re.I)
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s?(?:%|por ciento)")
FOLIO = re.compile(r"\bP-?\s?(\d{5})\b", re.I)
# Matched on accent-folded text, so "confirme" also covers "confirmé": require an object after the verb.
DONE = re.compile(
    r"(?<!no )(?<!aun no )\b(?:quedo|ya esta|ha sido|fue|esta)\s+(registrad|confirmad|cancelad|levantad)[oa]"
    r"|(?<!que )(?<!quieres que )\b(?:ya |he )(registr|confirm|cancel|levant)(?:e|ado)\s+(?:tu|su|el|la)\s+(?:pedido|orden|compra)")
HUMAN_PROMISE = re.compile(
    r"\b(?:te paso con|te comunico con|te transfiero|ya avise|(?:una persona|un asesor|alguien)(?: del equipo)? "
    r"(?:te|se) (?:va a |pondra |contactara|atendera|escribira|comunicara))")


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def amounts(text: str) -> list[float]:
    return [_num(a or b) for a, b in AMOUNT.findall(text)]


def _asserted(reply: str) -> list[float]:
    """Amounts the reply states as true. "Cuesta $248, no $10" corrects the customer, so $10 doesn't count."""
    return [_num(m[1] or m[2]) for m in AMOUNT.finditer(reply)
            if not re.search(r"\bno (?:cuesta |es |son |de |a |en |por )?$", reply[:m.start()].lower())]


def facts(rows: list[dict]) -> tuple[set[float], set[str], set[float]]:
    """Amounts, folios and percentages in tool results and in messages the server itself wrote."""
    money, folios, percents = set(), set(), set()
    for r in rows:
        if r["role"] in ("tool", "event"):
            blob = json.dumps(json.loads(r["content"])["result"], ensure_ascii=False) if r["role"] == "tool" else r["content"]
            money.update(amounts(blob))
            folios.update(FOLIO.findall(blob))
            percents.update(float(p) for p in PERCENT.findall(blob))
    return money, folios, percents


def check(reply: str, rows: list[dict]) -> list[str]:
    """Problems with a reply, given the conversation rows. Empty means it can be sent."""
    money, folios, percents = facts(rows)
    flat = fold(reply)
    said_by_customer = " ".join(r["content"] for r in rows if r["role"] == "user")
    counts = {int(n) for n in re.findall(r"\b\d{1,3}\b", said_by_customer + " " + reply)}
    problems = []
    for a in _asserted(reply):
        if a in money or any(m and abs(a - m * k) < 0.005 for m in money for k in counts):
            continue
        problems.append(f"amount:{a:g}")
    problems += [f"folio:{f}" for f in FOLIO.findall(reply) if f not in folios and f not in said_by_customer]
    problems += [f"percent:{p}" for p in PERCENT.findall(reply) if float(p) not in percents]
    m = DONE.search(flat)
    if m:
        kind = "cancel" if "cancel" in m[0] else "register"
        proof = "cancelad" if kind == "cancel" else "quedo registrado"
        seen = fold(" ".join(r["content"] for r in rows if r["role"] in ("tool", "event")))
        if proof not in seen and not (kind == "register" and '"status": "recibido"' in seen):
            problems.append(f"claims_{kind}")
    return problems


def promises_human(reply: str) -> bool:
    return bool(HUMAN_PROMISE.search(fold(reply)))
