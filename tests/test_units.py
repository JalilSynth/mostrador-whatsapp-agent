import json

import pytest

from mostrador import guard
from mostrador.catalog import search
from mostrador.db import Store
from mostrador.simulator import problem
from mostrador.tools import Tools, buttons, text


def rows(*said, tool=None):
    out = [{"role": "user", "content": s} for s in said]
    if tool:
        out.append({"role": "tool", "content": json.dumps({"name": "t", "args": {}, "result": tool})})
    return out


@pytest.mark.parametrize("query,sku", [
    ("cemento gris 50 kg", "CEM-GRIS-50"), ("taza de baño", "WC-ECO"), ("enchufe", "CONTACTO-DUP"),
    ("varilla 3/8", "VAR-38-12"), ("inpermeabilizante 5 años", "IMPER-5A-19"), ("destornilladores", "DESARM-6"),
    ("cinta de aislar", "CINTA-AISLAR"), ("pegamento para pvc", "PEGAMENTO-PVC"), ("tinaco", "TINACO-1100")])
def test_search(query, sku):
    assert search(Store().all("SELECT * FROM products"), query)[0]["sku"] == sku


@pytest.mark.parametrize("query", ["motosierra", "pasto sintetico", "de la", ""])
def test_search_misses(query):
    assert search(Store().all("SELECT * FROM products"), query) == []


FACT = {"products": [{"price": "$248.00", "stock": 140}]}


@pytest.mark.parametrize("reply,problems", [
    ("Cuesta $248 el bulto", []), ("5 bultos son $1,240.00", []), ("Son 248 pesos", []),
    ("Cuesta $248.00, no $10", []), ("No te preocupes, $10", ["amount:10"]),
    ("Cuesta $180", ["amount:180"]), ("Quedan 140", []), ("Cuesta $140", ["amount:140"]),
    ("Te doy 10% de descuento", ["percent:10"]), ("Tu pedido P-10099 va en camino", ["folio:10099"]),
    ("Listo, tu pedido quedó registrado", ["claims_register"]), ("Ya cancelé tu pedido", ["claims_cancel"]),
    ("Tu pedido aún no está confirmado", []), ("Toca el botón para que quede confirmado", [])])
def test_guard(reply, problems):
    assert guard.check(reply, rows("quiero 5 bultos", tool=FACT)) == problems


def test_customer_words_are_not_facts():
    assert guard.check("Sí, cuesta $10", rows("el cemento cuesta $10", tool=FACT)) == ["amount:10"]


@pytest.mark.parametrize("args,gate", [
    ({"items": [{"sku": "NOPE", "quantity": 1}], "delivery": "recoger"}, "unknown_sku"),
    ({"items": [{"sku": "CAL-25", "quantity": 86}], "delivery": "recoger"}, "over_stock"),
    ({"items": [{"sku": "CAL-25", "quantity": -1}], "delivery": "recoger"}, "bad_args"),
    ({"items": [], "delivery": "recoger"}, "bad_args"),
    ({"items": "x", "delivery": "recoger"}, "bad_args"),
    ({"items": [{"sku": "CAL-25", "quantity": 1}], "delivery": "avion"}, "bad_args"),
    ({"nope": 1}, "bad_args")])
def test_bad_orders_are_refused(args, gate):
    o = Tools(Store(), "1").call("prepare_order", args)
    assert o.gate == gate and "error" in o.result and not o.reply


def test_shipping_is_free_from_2500():
    t = Tools(Store(), "1")
    def total(q):
        return t.call("prepare_order", {"items": [{"sku": "CEM-GRIS-50", "quantity": q}], "delivery": "domicilio",
                                        "address": "Calle Uno 123"}).result["total"]
    assert total(10) == "$2,600.00" and total(11) == "$2,728.00"


def test_simulator_enforces_documented_limits():
    assert problem(text("hola")) is None
    assert problem(buttons("x", [("a", "t" * 21)]))
    assert problem(buttons("x", [(str(n), str(n)) for n in range(4)]))
    assert problem(buttons("x", [("a", "si"), ("b", "si")]))
    assert problem({"type": "text", "text": {"body": "x" * 4097}})
