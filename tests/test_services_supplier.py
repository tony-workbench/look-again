"""What the simulated supplier refuses: a bad request is answered with the field's name and never
changes the stock."""

import pytest
from fastapi.testclient import TestClient

from lookagain import bom, distributor

W = {"X-World": "t-bad"}
ORDER = {
    "po": "PO-B",
    "line": 123,
    "customer_ref": "PO-B-123",
    "mpn": bom.BY_LINE[123].mpn,
    "qty": 500,
    "unit_price": bom.BY_LINE[123].approved_price,
    "dist": "dk",
}


@pytest.fixture
def supplier():
    c = TestClient(distributor.app)
    assert c.post("/admin/world", json={"world": "t-bad"}).json() == {"world": "t-bad", "products": 161}
    return c


def stock(c):
    return c.get(f"/products/{ORDER['mpn']}", headers=W).json()["stock"]


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"qty": -5}, "qty"),
        ({"qty": 0}, "qty"),
        ({"qty": 1.5}, "qty"),
        ({"qty": "500"}, "qty"),
        ({"line": 999}, "line"),
        ({"unit_price": -1}, "unit_price"),
        ({"dist": "elsewhere"}, "dist"),
        ({"idempotency_key": "x"}, "idempotency_key"),
        ({"po": None}, "po"),
        ({"mpn": None}, "mpn"),
    ],
)
def test_a_wrong_field_is_named_and_takes_nothing(supplier, change, field):
    before = stock(supplier)
    body = {k: v for k, v in (ORDER | change).items() if v is not None}
    r = supplier.post("/orders", json=body, headers=W)
    assert r.status_code == 422 and r.json()["code"] == "BAD_FIELD" and field in r.json()["detail"]
    assert stock(supplier) == before
    assert supplier.get("/orders", params={"po": "PO-B"}, headers=W).json()["orders"] == []


def test_the_other_routes_check_their_bodies_too(supplier):
    assert supplier.post("/admin/world", json={}).status_code == 422
    assert supplier.post("/admin/world", json={"world": "x", "cfg": {"typo": 1}}).status_code == 422
    assert supplier.post("/admin/change", json={"world": "t-bad", "changes": [{"set": {}}]}).status_code == 422
    assert supplier.post("/orders/1/expedite", json={"fee_per_unit": -2}, headers=W).status_code == 422
    assert supplier.post("/orders", json=ORDER).json()["code"] == "NO_WORLD"
    gone = supplier.post("/orders", json=ORDER, headers={"X-World": "never made"})
    assert gone.status_code == 404 and gone.json()["code"] == "NO_SUCH_WORLD"
    assert supplier.post("/orders/99999999/expedite", json={"fee_per_unit": 1}, headers=W).status_code == 404


def test_an_order_is_answered_and_listed_with_the_same_numbers(supplier):
    out = supplier.post("/orders", json=ORDER, headers=W).json()
    assert out["status"] == "accepted" and out["ship_now"] == 500 and out["backorder"] == 0
    got = supplier.get("/orders", params={"po": "PO-B", "line": 123, "dist": "dk"}, headers=W).json()["orders"]
    assert [o["order_id"] for o in got] == [out["order_id"]] and got[0]["charged_unit_price"] == ORDER["unit_price"]
    book = supplier.get("/admin/orders", params={"world": "t-bad"}).json()["orders"][0]
    assert book["truth"]["stock_before"] == max(bom.BY_LINE[123].qty * 4, 2000) and book["expedites"] == 0


def test_a_world_can_be_deleted_with_everything_in_it(supplier):
    supplier.post("/orders", json=ORDER, headers=W)
    assert supplier.delete("/admin/world/t-bad").json() == {"ok": True}
    assert supplier.get("/admin/orders", params={"world": "t-bad"}).json()["orders"] == []
    assert supplier.post("/orders", json=ORDER, headers=W).status_code == 404


def test_health_names_the_service_and_its_code(supplier):
    h = supplier.get("/health").json()
    assert h["ok"] and h["service"] == "supplier" and set(h) == {"ok", "service", "commit"}
