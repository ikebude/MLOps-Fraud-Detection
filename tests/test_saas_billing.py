"""Plans, orders scored each month, limits and Paystack payments (Paystack itself is faked)."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.saas import billing
from src.saas.service import app
from src.saas.workspaces import get_control_plane

PASSWORD = "correct horse battery"
SECRET = "sk_test_" + "a" * 40


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tiny_model_dir: Path) -> TestClient:
    monkeypatch.setenv("MONIGUARD_CONTROL_DB", str(tmp_path / "control.db"))
    monkeypatch.setenv("MONIGUARD_DATA_DIR", str(tmp_path / "workspaces"))
    monkeypatch.setenv("MONIGUARD_MODELS_DIR", str(tiny_model_dir))
    monkeypatch.setenv("MONIGUARD_ADMIN_EMAILS", "admin@b.co")
    for name in ("MONIGUARD_PAYSTACK_SECRET_KEY", "MONIGUARD_BILLING_ENFORCE", "MONIGUARD_SMTP_HOST"):
        monkeypatch.delenv(name, raising=False)
    from src.saas import ratelimit

    ratelimit.reset_all()
    return TestClient(app)


_n = [0]


def _score(client: TestClient, token: str, ws: str):
    _n[0] += 1
    order = {"transaction_id": f"B{_n[0]}", "timestamp": "2026-10-05T12:00:00Z", "user_id": "U1", "amount": 20000}
    return client.post("/v1/orders/score", json=order, headers=_h(token, ws))


@pytest.fixture()
def small_plans(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIGUARD_BILLING_ENFORCE", "1")
    tiny = {
        "free": billing.Plan("free", "Free", 0, 2, 2),
        "growth": billing.Plan("growth", "Growth", 20000, 5, 5),
        "scale": billing.Plan("scale", "Scale", 75000, 50, 25),
    }
    monkeypatch.setattr(billing, "plans", lambda: tiny)


def _signup(client: TestClient, email: str, verified: bool = True) -> tuple[str, str]:
    r = client.post("/v1/auth/signup", json={"email": email, "password": PASSWORD, "workspace_name": "Shop"})
    assert r.status_code == 201, r.text
    if verified:
        with get_control_plane()._conn() as conn:
            conn.execute("UPDATE users SET email_verified = 1 WHERE email = ?", (email,))
    return r.json()["token"], r.json()["workspace"]["id"]


def _h(token: str, ws: str | None = None) -> dict:
    out = {"Authorization": f"Bearer {token}"}
    if ws:
        out["X-Workspace-Id"] = ws
    return out


def _signed(event: dict) -> tuple[bytes, dict]:
    raw = json.dumps(event).encode()
    sig = hmac.new(SECRET.encode(), raw, hashlib.sha512).hexdigest()
    return raw, {"x-paystack-signature": sig, "Content-Type": "application/json"}


def _charge(reference: str, amount: int, status: str = "success", currency: str = "NGN") -> dict:
    return {"event": "charge.success", "data": {"reference": reference, "amount": amount, "currency": currency, "status": status}}


def _start_checkout(client: TestClient, monkeypatch: pytest.MonkeyPatch, token: str, ws: str, plan: str = "growth") -> str:
    monkeypatch.setenv("MONIGUARD_PAYSTACK_SECRET_KEY", SECRET)
    calls: list = []

    def fake(method, path, body=None):
        calls.append((method, path, body))
        return {"authorization_url": "https://checkout.paystack.com/abc123", "reference": body["reference"]}

    monkeypatch.setattr(billing, "_paystack", fake)
    r = client.post(f"/v1/workspaces/{ws}/billing/checkout", json={"plan": plan}, headers=_h(token))
    assert r.status_code == 200, r.text
    assert r.json()["authorization_url"] == "https://checkout.paystack.com/abc123"
    _, _, body = calls[0]
    assert body["currency"] == "NGN" and body["amount"] == billing.plans()[plan].price_ngn * 100
    assert body["callback_url"].endswith("/app/#/billing")
    return r.json()["reference"]


# ---- Plans and usage -----------------------------------------------------------------------


def test_new_businesses_start_free_and_orders_are_counted(client: TestClient) -> None:
    token, ws = _signup(client, "ada@b.co")
    for _ in range(3):
        assert _score(client, token, ws).status_code == 200
    status = client.get(f"/v1/workspaces/{ws}/billing", headers=_h(token)).json()
    assert status["plan"]["code"] == "free"
    assert status["usage"]["orders"] == 3
    assert status["enforced"] is False and status["payments_enabled"] is False
    assert [p["code"] for p in status["plans"]] == ["free", "growth", "scale"]


def test_limits_are_only_counted_until_enforcement_is_on(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    token, ws = _signup(client, "ada@b.co")
    tiny = {"free": billing.Plan("free", "Free", 0, 1, 1), **{k: v for k, v in billing.plans().items() if k != "free"}}
    monkeypatch.setattr(billing, "plans", lambda: tiny)
    for _ in range(3):
        assert _score(client, token, ws).status_code == 200


def test_monthly_order_allowance(client: TestClient, small_plans: None) -> None:
    token, ws = _signup(client, "ada@b.co")
    assert _score(client, token, ws).status_code == 200
    assert _score(client, token, ws).status_code == 200
    r = _score(client, token, ws)
    assert r.status_code == 402
    assert "Billing page" in r.json()["detail"]
    assert client.get(f"/v1/workspaces/{ws}/billing", headers=_h(token)).json()["usage"]["orders"] == 2


def test_people_limit_counts_invitations(client: TestClient, small_plans: None) -> None:
    token, ws = _signup(client, "ada@b.co")
    r = client.post(f"/v1/workspaces/{ws}/members", json={"email": "new@b.co", "role": "analyst"}, headers=_h(token))
    assert r.status_code == 201
    r = client.post(f"/v1/workspaces/{ws}/members", json={"email": "two@b.co", "role": "analyst"}, headers=_h(token))
    assert r.status_code == 402
    # Changing the role of someone already in the workspace is not a new person.
    r = client.post(f"/v1/workspaces/{ws}/members", json={"email": "ada@b.co", "role": "owner"}, headers=_h(token))
    assert r.status_code == 201


# ---- Paying ------------------------------------------------------------------------------


def test_checkout_needs_payments_set_up_and_a_confirmed_email(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    token, ws = _signup(client, "ada@b.co", verified=False)
    r = client.post(f"/v1/workspaces/{ws}/billing/checkout", json={"plan": "growth"}, headers=_h(token))
    assert r.status_code == 503
    monkeypatch.setenv("MONIGUARD_PAYSTACK_SECRET_KEY", SECRET)
    r = client.post(f"/v1/workspaces/{ws}/billing/checkout", json={"plan": "growth"}, headers=_h(token))
    assert r.status_code == 403
    r = client.post(f"/v1/workspaces/{ws}/billing/checkout", json={"plan": "free"}, headers=_h(token))
    assert r.status_code == 422


def test_only_owners_pay(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    owner, ws = _signup(client, "ada@b.co")
    analyst, _ = _signup(client, "bola@b.co")
    client.post(f"/v1/workspaces/{ws}/members", json={"email": "bola@b.co", "role": "analyst"}, headers=_h(owner))
    monkeypatch.setenv("MONIGUARD_PAYSTACK_SECRET_KEY", SECRET)
    r = client.post(f"/v1/workspaces/{ws}/billing/checkout", json={"plan": "growth"}, headers=_h(analyst))
    assert r.status_code == 403
    seen = client.get(f"/v1/workspaces/{ws}/billing", headers=_h(analyst)).json()
    assert "payments" not in seen


def test_checkout_only_sends_people_to_paystack(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    token, ws = _signup(client, "ada@b.co")
    monkeypatch.setenv("MONIGUARD_PAYSTACK_SECRET_KEY", SECRET)
    monkeypatch.setattr(billing, "_paystack", lambda *a, **k: {"authorization_url": "https://evil.example.com/pay"})
    r = client.post(f"/v1/workspaces/{ws}/billing/checkout", json={"plan": "growth"}, headers=_h(token))
    assert r.status_code == 502


def test_signed_webhook_upgrades_the_business_once(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    token, ws = _signup(client, "ada@b.co")
    ref = _start_checkout(client, monkeypatch, token, ws)
    amount = billing.plans()["growth"].price_ngn * 100

    raw, headers = _signed(_charge(ref, amount))
    bad = client.post("/v1/billing/paystack/webhook", content=raw, headers={**headers, "x-paystack-signature": "0" * 128})
    assert bad.status_code == 401
    assert client.post("/v1/billing/paystack/webhook", content=raw, headers=headers).status_code == 200
    status = client.get(f"/v1/workspaces/{ws}/billing", headers=_h(token)).json()
    assert status["plan"]["code"] == "growth"
    end = status["current_period_end"]
    assert 29 * 86400 < end - time.time() <= 30 * 86400
    assert status["payments"][0]["status"] == "paid"

    # Paystack retries webhooks; a repeat must not add another month.
    client.post("/v1/billing/paystack/webhook", content=raw, headers=headers)
    assert client.get(f"/v1/workspaces/{ws}/billing", headers=_h(token)).json()["current_period_end"] == end


def test_wrong_amount_or_currency_does_not_upgrade(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    token, ws = _signup(client, "ada@b.co")
    ref = _start_checkout(client, monkeypatch, token, ws)
    raw, headers = _signed(_charge(ref, 100))
    assert client.post("/v1/billing/paystack/webhook", content=raw, headers=headers).status_code == 200
    status = client.get(f"/v1/workspaces/{ws}/billing", headers=_h(token)).json()
    assert status["plan"]["code"] == "free"
    assert status["payments"][0]["status"] == "failed"

    ref2 = _start_checkout(client, monkeypatch, token, ws)
    amount = billing.plans()["growth"].price_ngn * 100
    raw, headers = _signed(_charge(ref2, amount, currency="USD"))
    client.post("/v1/billing/paystack/webhook", content=raw, headers=headers)
    assert client.get(f"/v1/workspaces/{ws}/billing", headers=_h(token)).json()["plan"]["code"] == "free"


def test_unknown_events_and_references_are_ignored(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIGUARD_PAYSTACK_SECRET_KEY", SECRET)
    for event in (_charge("mg_unknown", 1500000), {"event": "subscription.create", "data": {}}):
        raw, headers = _signed(event)
        assert client.post("/v1/billing/paystack/webhook", content=raw, headers=headers).status_code == 200


def test_paying_early_adds_to_the_days_left(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    token, ws = _signup(client, "ada@b.co")
    amount = billing.plans()["growth"].price_ngn * 100
    for _ in range(2):
        ref = _start_checkout(client, monkeypatch, token, ws)
        raw, headers = _signed(_charge(ref, amount))
        client.post("/v1/billing/paystack/webhook", content=raw, headers=headers)
    end = client.get(f"/v1/workspaces/{ws}/billing", headers=_h(token)).json()["current_period_end"]
    assert 59 * 86400 < end - time.time() <= 60 * 86400


def test_verify_asks_paystack_for_this_businesss_payments_only(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    token, ws = _signup(client, "ada@b.co")
    other, other_ws = _signup(client, "bola@b.co")
    ref = _start_checkout(client, monkeypatch, token, ws, plan="scale")
    amount = billing.plans()["scale"].price_ngn * 100
    monkeypatch.setattr(billing, "_paystack", lambda m, p, b=None: {"amount": amount, "currency": "NGN", "status": "success"})
    assert client.post(f"/v1/workspaces/{other_ws}/billing/verify", json={"reference": ref}, headers=_h(other)).status_code == 404
    r = client.post(f"/v1/workspaces/{ws}/billing/verify", json={"reference": ref}, headers=_h(token))
    assert r.status_code == 200
    assert r.json()["plan"]["code"] == "scale"


def test_unpaid_plans_lapse_after_the_grace_days(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    token, ws = _signup(client, "ada@b.co")
    ref = _start_checkout(client, monkeypatch, token, ws)
    raw, headers = _signed(_charge(ref, billing.plans()["growth"].price_ngn * 100))
    client.post("/v1/billing/paystack/webhook", content=raw, headers=headers)
    with get_control_plane()._conn() as conn:
        conn.execute("UPDATE subscriptions SET current_period_end = ?", (time.time() - 2 * 86400,))
    assert client.get(f"/v1/workspaces/{ws}/billing", headers=_h(token)).json()["plan"]["code"] == "growth"
    with get_control_plane()._conn() as conn:
        conn.execute("UPDATE subscriptions SET current_period_end = ?", (time.time() - 4 * 86400,))
    status = client.get(f"/v1/workspaces/{ws}/billing", headers=_h(token)).json()
    assert status["plan"]["code"] == "free" and status["lapsed"] is True


# ---- Admin -------------------------------------------------------------------------------


def test_admin_can_give_a_plan_by_hand(client: TestClient) -> None:
    admin, _ = _signup(client, "admin@b.co")
    token, ws = _signup(client, "ada@b.co")
    r = client.post(f"/v1/admin/workspaces/{ws}/plan", json={"plan": "scale", "days": 90}, headers=_h(token))
    assert r.status_code == 403
    r = client.post(f"/v1/admin/workspaces/{ws}/plan", json={"plan": "scale", "days": 90}, headers=_h(admin))
    assert r.status_code == 200 and r.json()["plan"] == "scale"
    listed = {w["id"]: w for w in client.get("/v1/admin/workspaces", headers=_h(admin)).json()["workspaces"]}
    assert listed[ws]["plan"] == "scale"
    r = client.post(f"/v1/admin/workspaces/{ws}/plan", json={"plan": "free", "days": 0}, headers=_h(admin))
    assert r.json()["plan"] == "free"
    assert client.post(f"/v1/admin/workspaces/{ws}/plan", json={"plan": "gold", "days": 1}, headers=_h(admin)).status_code == 422
