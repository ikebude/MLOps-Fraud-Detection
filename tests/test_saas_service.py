"""Moniguard as a service: merchants, API keys, scoring with memory, reviews and outcomes."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PASSWORD = "correct horse battery"


def _order(i: int, **over) -> dict:
    base = {
        "transaction_id": f"T{i:05d}",
        "timestamp": f"2026-10-{1 + i % 28:02d}T{10 + i % 10:02d}:00:00+01:00",
        "user_id": f"U{i % 7}",
        "amount": 15000 + 1000 * (i % 9),
        "registration_date": "2025-06-01T09:00:00Z",
        "account_status": "verified",
        "device_id": f"D{i % 5}",
        "device_type": "Mobile",
        "browser": "Chrome",
        "ip_address": f"41.58.{i % 4}.{10 + i % 3}",
        "phone_number": f"+23480{i % 7:08d}",
        "delivery_address": f"{i % 7} Allen Avenue, Ikeja, Lagos",
        "category": "Electronics",
        "price": 15000,
        "quantity": 1,
        "payment_method": "pay_on_delivery",
        "vendor_id": "V1",
        "product_id": f"P{i % 3}",
        "session_duration": 300,
    }
    base.update(over)
    return base


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tiny_model_dir: Path) -> TestClient:
    monkeypatch.setenv("MONIGUARD_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("MONIGUARD_DATA_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("MONIGUARD_MODELS_DIR", str(tiny_model_dir))
    monkeypatch.setenv("MONIGUARD_ADMIN_EMAILS", "admin@b.co")
    from src.saas import ratelimit
    from src.saas.service import app

    ratelimit.reset_all()
    return TestClient(app)


def _signup(client: TestClient, email: str, name: str = "Ada Gadgets") -> tuple[str, str]:
    r = client.post("/v1/auth/signup", json={"email": email, "password": PASSWORD, "workspace_name": name})
    assert r.status_code == 201, r.text
    return r.json()["token"], r.json()["workspace"]["id"]


def _h(token: str, ws: str | None = None) -> dict:
    h = {"Authorization": f"Bearer {token}"}
    if ws:
        h["X-Workspace-Id"] = ws
    return h


def _key(client: TestClient, token: str, ws: str) -> str:
    r = client.post(f"/v1/workspaces/{ws}/api-keys", json={"name": "Checkout"}, headers=_h(token))
    assert r.status_code == 201
    assert r.json()["key"].startswith("mgk_")
    return r.json()["key"]


def test_an_api_key_scores_orders_and_later_ones_use_history(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    first = client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": key})
    assert first.status_code == 200, first.text
    body = first.json()
    assert 0 <= body["score"] <= 1000 and body["decision"] in {"approve", "review", "block"}
    assert body["history_used"] is False
    for i in range(2, 12):
        client.post("/v1/orders/score", json=_order(i), headers={"X-API-Key": key})
    later = client.post("/v1/orders/score", json=_order(40), headers={"X-API-Key": key}).json()
    assert later["history_used"] is True and later["history_orders"] >= 1


def test_only_earlier_orders_count_as_history(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    client.post("/v1/orders/score", json=_order(1, timestamp="2026-10-20T10:00:00Z"), headers={"X-API-Key": key})
    earlier = client.post("/v1/orders/score", json=_order(2, timestamp="2026-10-01T10:00:00Z"), headers={"X-API-Key": key})
    assert earlier.json()["history_used"] is False


def test_resending_an_order_returns_the_stored_result(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    a = client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": key}).json()
    b = client.post("/v1/orders/score", json=_order(1, amount=999999), headers={"X-API-Key": key}).json()
    assert b["duplicate"] is True and b["score"] == a["score"]


def test_merchants_never_see_each_others_orders(client: TestClient) -> None:
    ada, ada_ws = _signup(client, "ada@b.co")
    bola, bola_ws = _signup(client, "bola@b.co", "Bola Stores")
    client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": _key(client, ada, ada_ws)})
    bola_key = _key(client, bola, bola_ws)
    assert client.get("/v1/orders/T00001", headers={"X-API-Key": bola_key}).status_code == 404
    assert client.get("/v1/orders", headers=_h(ada, bola_ws)).status_code == 404
    # Bola's first order with the same customer details has no history: Ada's orders don't leak.
    assert client.post("/v1/orders/score", json=_order(2), headers={"X-API-Key": bola_key}).json()["history_used"] is False


def test_phone_numbers_and_addresses_are_not_stored_in_plain_text(client: TestClient, tmp_path: Path) -> None:
    token, ws = _signup(client, "ada@b.co")
    client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": _key(client, token, ws)})
    raw = (tmp_path / "workspaces" / ws / "orders.db").read_bytes()
    assert b"+2348" not in raw and b"Allen Avenue" not in raw
    shown = client.get("/v1/orders/T00001", headers=_h(token, ws)).json()
    assert shown["order"]["phone_number"] == "on file"


def test_orders_reject_unknown_fields_and_bad_values(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    for bad in (_order(1, full_name="Ada Obi"), _order(1, timestamp="yesterday"), _order(1, amount=-5),
                _order(1, payment_status="maybe")):
        assert client.post("/v1/orders/score", json=bad, headers={"X-API-Key": key}).status_code == 422
    minimal = {"transaction_id": "M1", "timestamp": "2026-10-05T12:00:00Z", "user_id": "U9", "amount": 25000}
    assert client.post("/v1/orders/score", json=minimal, headers={"X-API-Key": key}).status_code == 200


def test_review_queue_and_reviews_need_a_person(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    # Thresholds of 0 and 1001 send every order to review (a merchant may choose to check everything).
    assert client.put(f"/v1/workspaces/{ws}/settings", json={"review": 0, "block": 1001}, headers=_h(token)).status_code == 200
    scored = client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": key}).json()
    assert scored["decision"] == "review"
    queue = client.get("/v1/review-queue", headers=_h(token, ws)).json()["orders"]
    assert [o["transaction_id"] for o in queue] == ["T00001"]

    by_key = client.post("/v1/orders/T00001/review", json={"action": "approve"}, headers={"X-API-Key": key})
    assert by_key.status_code == 403
    done = client.post("/v1/orders/T00001/review", json={"action": "reject", "note": "Phone off"}, headers=_h(token, ws))
    assert done.status_code == 200 and done.json()["review_status"] == "rejected"
    again = client.post("/v1/orders/T00001/review", json={"action": "approve"}, headers=_h(token, ws))
    assert again.status_code == 409
    assert client.get("/v1/review-queue", headers=_h(token, ws)).json()["orders"] == []


def test_outcomes_feed_the_stats(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    client.put(f"/v1/workspaces/{ws}/settings", json={"review": 0, "block": 1001}, headers=_h(token))
    client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": key})
    client.put(f"/v1/workspaces/{ws}/settings", json={"review": 1000, "block": 1001}, headers=_h(token))
    client.post("/v1/orders/score", json=_order(2), headers={"X-API-Key": key})
    assert client.post("/v1/orders/T00001/outcome", json={"outcome": "fraud"}, headers={"X-API-Key": key}).status_code == 200
    assert client.post("/v1/orders/T00002/outcome", json={"outcome": "fraud"}, headers={"X-API-Key": key}).status_code == 200
    assert client.post("/v1/orders/NOPE/outcome", json={"outcome": "fraud"}, headers={"X-API-Key": key}).status_code == 404
    s = client.get("/v1/stats", headers=_h(token, ws)).json()
    assert s["labelled"]["flagged_and_fraud"] == 1 and s["labelled"]["passed_but_fraud"] == 1
    assert s["labelled"]["share_of_fraud_caught"] == 0.5


def test_only_owners_change_thresholds_and_lines_must_be_in_order(client: TestClient) -> None:
    owner, ws = _signup(client, "ada@b.co")
    analyst, _ = _signup(client, "bola@b.co", "Bola")
    client.post(f"/v1/workspaces/{ws}/members", json={"email": "bola@b.co", "role": "analyst"}, headers=_h(owner))
    assert client.put(f"/v1/workspaces/{ws}/settings", json={"review": 200, "block": 600}, headers=_h(analyst)).status_code == 403
    assert client.put(f"/v1/workspaces/{ws}/settings", json={"review": 700, "block": 600}, headers=_h(owner)).status_code == 422
    assert client.get(f"/v1/workspaces/{ws}/settings", headers=_h(analyst)).json()["thresholds"] == {"review": 300, "block": 700}


def test_keys_can_be_revoked_and_suspension_stops_scoring(client: TestClient) -> None:
    admin, _ = _signup(client, "admin@b.co", "Platform")
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    assert client.post(f"/v1/admin/workspaces/{ws}/suspend", json={"suspended": True}, headers=_h(admin)).status_code == 200
    assert client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": key}).status_code == 403
    client.post(f"/v1/admin/workspaces/{ws}/suspend", json={"suspended": False}, headers=_h(admin))
    [k] = client.get(f"/v1/workspaces/{ws}/api-keys", headers=_h(token)).json()["api_keys"]
    assert client.delete(f"/v1/workspaces/{ws}/api-keys/{k['id']}", headers=_h(token)).status_code == 204
    assert client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": key}).status_code == 401


def test_no_credentials_and_odd_ids_are_refused_cleanly(client: TestClient) -> None:
    assert client.post("/v1/orders/score", json=_order(1)).status_code == 401
    assert client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": "mgk_made_up"}).status_code == 401
    token, ws = _signup(client, "ada@b.co")
    for path in ("/v1/workspaces/..%2F..%2Fetc/settings", "/v1/workspaces/ws_0000000000000000/settings"):
        assert 400 <= client.get(path, headers=_h(token)).status_code < 500
    r = client.get("/health")
    assert r.headers["X-Frame-Options"] == "DENY" and r.headers["X-Content-Type-Options"] == "nosniff"
