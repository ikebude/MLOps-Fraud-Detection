"""Dec 2026 revamp: next steps for pay-on-delivery orders, delivery results, transfer checks,
past-order import, what-if lines, and what every customer can do with their account and data."""

from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_saas_service import PASSWORD, _h, _key, _order, _signup


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tiny_model_dir: Path) -> TestClient:
    monkeypatch.setenv("MONIGUARD_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("MONIGUARD_DATA_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("MONIGUARD_MODELS_DIR", str(tiny_model_dir))
    for name in ("MONIGUARD_LEGAL_NAME", "MONIGUARD_LEGAL_REVIEWED"):
        monkeypatch.delenv(name, raising=False)
    from src.saas import ratelimit
    from src.saas.service import app

    ratelimit.reset_all()
    return TestClient(app)


# ---- the parts that need no model ---------------------------------------------------------


def test_one_phone_written_three_ways_hashes_the_same() -> None:
    from src.saas.orders import address_key, keyed_hash, phone_key

    key = b"k" * 32
    hashes = {keyed_hash(phone_key(p), key) for p in ("0803 123 4567", "+2348031234567", "2348031234567")}
    assert len(hashes) == 1
    assert address_key("No 5, Ade Street, opp. Shoprite") == address_key("5 ade st opposite shoprite")


def test_a_time_without_an_offset_is_lagos_time() -> None:
    from src.saas.orders import to_utc_iso

    assert to_utc_iso("2026-12-21T10:30:00") == "2026-12-21T09:30:00+00:00"
    assert to_utc_iso("2026-12-21T10:30:00Z") == "2026-12-21T10:30:00+00:00"


def test_age_and_gender_never_reach_scoring() -> None:
    from src.saas.orders import Order, to_payload

    a = to_payload(Order(**_order(1, age=19, gender="female")), b"k" * 32)
    b = to_payload(Order(**_order(1, age=70, gender="male")), b"k" * 32)
    assert a == b


def test_the_ladder_climbs_with_the_score_and_the_rules_override_it() -> None:
    from src.saas import ladder

    lines, steps = {"review": 300, "block": 700}, ladder.DEFAULT_LADDER
    pod = {"payment_method": "pay_on_delivery", "amount": 50000, "transaction_id": "T1"}
    got = [ladder.next_step(s, lines, steps, pod, {})["next_step"] for s in (100, 350, 500, 650, 800)]
    assert got == ["approve", "confirm", "delivery_fee", "deposit", "block"]
    assert ladder.next_step(650, lines, steps, pod, {"delivered": 2})["next_step"] == "approve"  # known good
    assert ladder.next_step(800, lines, steps, pod, {"delivered": 5})["next_step"] == "block"  # but not past block
    assert ladder.next_step(100, lines, steps, pod, {"refused": 2, "no_answer": 1})["next_step"] == "prepay"
    transfer = ladder.next_step(100, lines, steps, {**pod, "payment_method": "Bank Transfer"}, {})
    assert transfer["next_step"] == "approve" and transfer["money_check"] is True
    assert "₦50,000" in ladder.next_step(350, lines, steps, pod, {}, "Ada Gadgets")["confirm_message"]
    with pytest.raises(ValueError):
        ladder.check_ladder(lines, {"delivery_fee": 600, "deposit": 500})


# ---- through the service ------------------------------------------------------------------


def test_scores_come_with_a_next_step(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    body = client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": key}).json()
    assert body["next_step"] in {"approve", "confirm", "delivery_fee", "deposit", "prepay", "block"}
    assert body["next_step_label"] and body["next_step_why"]


def test_three_failed_deliveries_mean_payment_before_dispatch(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    phone = "0803 555 0000"
    for i, status in enumerate(("refused", "no_answer", "rescheduled")):
        o = _order(100 + i, phone_number=phone, timestamp=f"2026-10-0{1 + i}T10:00:00+01:00")
        client.post("/v1/orders/score", json=o, headers={"X-API-Key": key})
        r = client.post(f"/v1/orders/{o['transaction_id']}/delivery", json={"status": status}, headers={"X-API-Key": key})
        assert r.status_code == 200 and r.json()["delivery_status"] == status
    # The same phone written another way still counts.
    nxt = client.post("/v1/orders/score", json=_order(200, phone_number="+2348035550000",
                                                         timestamp="2026-10-09T10:00:00+01:00"), headers={"X-API-Key": key}).json()
    assert nxt["failed_deliveries"] == 3
    assert nxt["next_step"] in ("prepay", "block")
    assert client.post("/v1/orders/T00100/delivery", json={"status": "lost"}, headers={"X-API-Key": key}).status_code == 422


def test_transfer_orders_wait_for_a_person_to_check_the_money(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    body = client.post("/v1/orders/score", json=_order(1, payment_method="Bank Transfer"), headers={"X-API-Key": key}).json()
    if body["decision"] == "block":
        pytest.skip("the tiny test model blocked this order")
    assert body["money_check"] is True
    waiting = client.get("/v1/orders?awaiting_money=true", headers={"X-API-Key": key}).json()["orders"]
    assert [o["transaction_id"] for o in waiting] == ["T00001"]
    assert client.post("/v1/orders/T00001/money-arrived", headers={"X-API-Key": key}).status_code == 403  # a person, not a key
    r = client.post("/v1/orders/T00001/money-arrived", headers=_h(token, ws))
    assert r.status_code == 200 and r.json()["payment_confirmed_at"]
    assert client.post("/v1/orders/T00001/money-arrived", headers=_h(token, ws)).status_code == 409
    assert client.get("/v1/orders?awaiting_money=true", headers={"X-API-Key": key}).json()["orders"] == []


def test_past_orders_import_with_outcomes_and_make_a_known_good_customer(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    csv_text = (
        "Store export\n\n"
        "Order ID,Date,Customer,Phone,Amount,Payment Method,Outcome,Delivery Status\n"
        "P1,03/09/2026,C1,08031110000,\"N25,000\",pay on delivery,legit,delivered\n"
        "P2,10/09/2026,C1,+2348031110000,30k,pay on delivery,legit,delivered\n"
        "P3,12/09/2026,C2,08032220000,15000,pay on delivery,,refused\n"
        "P4,not a date,C3,,1000,,,\n"
    )
    r = client.post("/v1/orders/import", content=csv_text.encode(), headers={**_h(token, ws), "Content-Type": "text/csv"})
    assert r.status_code == 200, r.text
    assert r.json()["added"] == 3 and r.json()["rows_with_problems"] == 1 and "Line 7" in r.json()["problems"][0]
    again = client.post("/v1/orders/import", content=csv_text.encode(), headers={**_h(token, ws), "Content-Type": "text/csv"})
    assert again.json()["skipped_existing"] == 3
    key = _key(client, token, ws)
    nxt = client.post("/v1/orders/score", json=_order(50, phone_number="0803 111 0000", user_id="C1"),
                      headers={"X-API-Key": key}).json()
    assert nxt["known_good"] is True and nxt["decision"] in ("approve", "block")
    usage = client.get(f"/v1/workspaces/{ws}/billing", headers=_h(token)).json()["usage"]["orders"]
    assert usage == 1  # imported orders don't count towards the plan


def test_what_if_shows_the_effect_of_new_lines_before_saving(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    for i in range(1, 15):
        client.post("/v1/orders/score", json=_order(i), headers={"X-API-Key": key})
    w = client.get(f"/v1/workspaces/{ws}/what-if?review=0&block=1001", headers=_h(token)).json()
    assert w["orders"] == 14 and w["proposed"]["review"] == 14 and w["proposed"]["block"] == 0
    assert client.get(f"/v1/workspaces/{ws}/what-if?review=500&block=400", headers=_h(token)).status_code == 422
    saved = client.put(f"/v1/workspaces/{ws}/settings", json={"review": 300, "block": 700,
                       "steps": {"delivery_fee": 400, "deposit": 600}}, headers=_h(token))
    assert saved.json()["steps"] == {"delivery_fee": 400, "deposit": 600}
    bad = client.put(f"/v1/workspaces/{ws}/settings", json={"review": 300, "block": 700,
                     "steps": {"delivery_fee": 650, "deposit": 600}}, headers=_h(token))
    assert bad.status_code == 422


def test_legal_pages_security_txt_and_request_ids(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIGUARD_LEGAL_NAME", "Example Ventures")
    for page in ("terms", "privacy", "refunds"):
        r = client.get(f"/legal/{page}")
        assert r.status_code == 200 and "Example Ventures" in r.text and "Draft" in r.text
    assert "Age and gender are not used" in client.get("/legal/privacy").text
    assert client.get("/.well-known/security.txt").text.startswith("Contact: mailto:")
    assert len(client.get("/health").headers["X-Request-Id"]) == 16


def test_sign_ins_idle_out_and_can_be_ended(client: TestClient) -> None:
    from src.saas import accounts
    from src.saas.workspaces import get_control_plane

    token, _ = _signup(client, "ada@b.co")
    other = client.post("/v1/auth/login", json={"email": "ada@b.co", "password": PASSWORD}).json()["token"]
    sessions = client.get("/v1/me/sessions", headers=_h(token)).json()["sessions"]
    assert len(sessions) == 2
    assert client.post("/v1/me/sessions/end-others", headers=_h(token)).json()["ended"] == 1
    assert client.get("/v1/me", headers=_h(other)).status_code == 401
    with get_control_plane()._conn() as conn:
        conn.execute("UPDATE sessions SET last_seen_at = ?", (time.time() - accounts.SESSION_IDLE_SECONDS - 5,))
    assert client.get("/v1/me", headers=_h(token)).status_code == 401


def test_common_passwords_are_refused(client: TestClient) -> None:
    r = client.post("/v1/auth/signup", json={"email": "x@b.co", "password": "password123", "workspace_name": "Shop"})
    assert r.status_code == 422


def test_export_close_and_delete(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": key})
    r = client.get(f"/v1/workspaces/{ws}/export", headers=_h(token))
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    orders = zf.read("orders.csv").decode()
    assert "T00001" in orders and "+2348" not in orders and "on file" in orders
    assert "business.json" in zf.namelist()
    csv_text = client.get(f"/v1/workspaces/{ws}/audit.csv", headers=_h(token)).text
    assert csv_text.startswith("time_utc,user_id,action")

    _, ws2 = token, client.post("/v1/workspaces", json={"name": "Second Shop"}, headers=_h(token)).json()["id"]
    assert client.post(f"/v1/workspaces/{ws2}/close", json={"confirm_name": "Second"}, headers=_h(token)).status_code == 422
    assert client.post(f"/v1/workspaces/{ws2}/close", json={"confirm_name": "Second Shop"}, headers=_h(token)).status_code == 200
    r = client.post("/v1/me/delete", json={"password": PASSWORD, "confirm": "DELETE"}, headers=_h(token))
    assert r.status_code == 200 and r.json()["workspaces_deleted"] == 1
    assert client.post("/v1/auth/login", json={"email": "ada@b.co", "password": PASSWORD}).status_code == 401
