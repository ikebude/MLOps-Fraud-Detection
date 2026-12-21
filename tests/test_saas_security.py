"""Attacks a merchant service has to survive. Each test is one thing an attacker would try.

The written review that goes with these is docs/SECURITY.md.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_saas_service import PASSWORD, _h, _key, _order, _signup, client  # noqa: F401  (client is a fixture)


def _two_merchants(client: TestClient):  # noqa: F811
    a_token, a_ws = _signup(client, "ada@b.co", "Ada Gadgets")
    b_token, b_ws = _signup(client, "bola@b.co", "Bola Fashion")
    a_key, b_key = _key(client, a_token, a_ws), _key(client, b_token, b_ws)
    assert client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": a_key}).status_code == 200
    return (a_token, a_ws, a_key), (b_token, b_ws, b_key)


def test_one_merchant_cannot_reach_another_merchants_orders(client: TestClient) -> None:  # noqa: F811
    (a_token, a_ws, _), (b_token, b_ws, b_key) = _two_merchants(client)
    # B's key only ever sees B's workspace, whatever header is added.
    for path in ("/v1/orders/T00001", "/v1/orders/T00001/outcome"):
        method = client.get if path.endswith("T00001") else client.post
        kwargs = {} if method is client.get else {"json": {"outcome": "fraud"}}
        r = method(path, headers={"X-API-Key": b_key, "X-Workspace-Id": a_ws}, **kwargs)
        assert r.status_code == 404, (path, r.status_code)
    assert client.get("/v1/orders", headers={"X-API-Key": b_key}).json()["orders"] == []
    # B signed in, naming A's workspace: told it doesn't exist, the same as a made-up id.
    for ws in (a_ws, "ws_0000000000000000", "../../control"):
        r = client.get("/v1/orders", headers=_h(b_token, ws))
        assert r.status_code == 404 and r.json()["detail"] == "Workspace not found", ws
    for path in (f"/v1/workspaces/{a_ws}/api-keys", f"/v1/workspaces/{a_ws}/members", f"/v1/workspaces/{a_ws}/audit",
                 f"/v1/workspaces/{a_ws}/settings"):
        assert client.get(path, headers=_h(b_token)).status_code == 404, path
    # A's data is untouched.
    assert client.get("/v1/orders/T00001", headers=_h(a_token, a_ws)).json()["outcome"] is None


def test_the_same_transaction_id_at_two_merchants_stays_separate(client: TestClient) -> None:  # noqa: F811
    (a_token, a_ws, a_key), (b_token, b_ws, b_key) = _two_merchants(client)
    r = client.post("/v1/orders/score", json=_order(1, amount=999999), headers={"X-API-Key": b_key})
    assert r.status_code == 200 and r.json()["duplicate"] is False
    assert client.get("/v1/orders/T00001", headers=_h(a_token, a_ws)).json()["amount"] != 999999


def test_api_keys_cannot_manage_the_account(client: TestClient) -> None:  # noqa: F811
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    for method, path, body in (
        ("POST", f"/v1/workspaces/{ws}/api-keys", {"name": "x"}),
        ("GET", f"/v1/workspaces/{ws}/members", None),
        ("PUT", f"/v1/workspaces/{ws}/settings", {"review": 1, "block": 2}),
        ("GET", "/v1/me", None),
        ("GET", "/v1/admin/workspaces", None),
    ):
        r = client.request(method, path, json=body, headers={"X-API-Key": key})
        assert r.status_code == 401, (path, r.status_code)


def test_analysts_cannot_do_owner_work_and_users_cannot_do_admin_work(client: TestClient) -> None:  # noqa: F811
    owner, ws = _signup(client, "ada@b.co")
    analyst, _ = _signup(client, "bola@b.co", "Bola")
    client.post(f"/v1/workspaces/{ws}/members", json={"email": "bola@b.co", "role": "analyst"}, headers=_h(owner))
    assert client.post(f"/v1/workspaces/{ws}/api-keys", json={"name": "x"}, headers=_h(analyst)).status_code == 403
    assert client.post(f"/v1/workspaces/{ws}/members", json={"email": "c@b.co", "role": "owner"}, headers=_h(analyst)).status_code == 403
    for path in ("/v1/admin/workspaces", "/v1/admin/users", "/v1/admin/audit"):
        assert client.get(path, headers=_h(owner)).status_code == 403
    assert client.post(f"/v1/admin/workspaces/{ws}/suspend", json={"suspended": True}, headers=_h(owner)).status_code == 403


@pytest.mark.parametrize("headers", [
    {"Authorization": "Bearer not-a-real-session"},
    {"Authorization": "Basic YWRhOnBhc3M="},
    {"X-API-Key": "mgk_" + "0" * 40},
    {"X-API-Key": "sk_live_something"},
    {},
])
def test_made_up_credentials_get_nothing(client: TestClient, headers: dict) -> None:  # noqa: F811
    _signup(client, "ada@b.co")
    r = client.post("/v1/orders/score", json=_order(1), headers=headers)
    assert r.status_code in (400, 401, 403), r.status_code
    assert client.get("/v1/me", headers=headers).status_code in (401, 403)


def test_signed_out_and_revoked_credentials_stop_working(client: TestClient) -> None:  # noqa: F811
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    key_id = client.get(f"/v1/workspaces/{ws}/api-keys", headers=_h(token)).json()["api_keys"][0]["id"]
    assert client.delete(f"/v1/workspaces/{ws}/api-keys/{key_id}", headers=_h(token)).status_code == 204
    assert client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": key}).status_code == 401
    assert client.post("/v1/auth/logout", headers=_h(token)).status_code == 204
    assert client.get("/v1/me", headers=_h(token)).status_code == 401


def test_password_guessing_is_cut_off(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    _signup(client, "ada@b.co")
    codes = [client.post("/v1/auth/login", json={"email": "ada@b.co", "password": f"wrong guess {i}"}).status_code
             for i in range(7)]
    assert codes[:5] == [401] * 5 and 429 in codes[5:]
    # Even the right password is refused while the block lasts.
    r = client.post("/v1/auth/login", json={"email": "ada@b.co", "password": PASSWORD})
    assert r.status_code == 429


def test_sign_in_and_sign_up_are_rate_limited_per_address(client: TestClient) -> None:  # noqa: F811
    codes = [client.post("/v1/auth/login", json={"email": f"u{i}@b.co", "password": "whatever123"}).status_code
             for i in range(15)]
    assert 429 in codes
    limited = client.post("/v1/auth/login", json={"email": "z@b.co", "password": "whatever123"})
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) >= 1


def test_scoring_is_rate_limited_per_merchant(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from src.saas import ratelimit

    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    monkeypatch.setattr(ratelimit.SCORE_WORKSPACE_LIMIT, "limit", 3)
    codes = [client.post("/v1/orders/score", json=_order(i), headers={"X-API-Key": key}).status_code for i in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[3] == 429


def test_oversized_and_malformed_bodies_are_refused(client: TestClient) -> None:  # noqa: F811
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    big = client.post("/v1/orders/score", content=b"{" + b" " * 300_000 + b"}",
                      headers={"X-API-Key": key, "Content-Type": "application/json"})
    assert big.status_code == 413
    for body in (b"not json", b"[]", b'{"transaction_id": {"$ne": null}}', json.dumps(_order(1, amount=1e300)).encode()):
        r = client.post("/v1/orders/score", content=body, headers={"X-API-Key": key, "Content-Type": "application/json"})
        assert r.status_code == 422, body[:40]
    bad_id = _order(1, transaction_id="T1\nSet-Cookie: x=1")
    assert client.post("/v1/orders/score", json=bad_id, headers={"X-API-Key": key}).status_code == 422


def test_injection_text_is_stored_as_text(client: TestClient, tmp_path: Path) -> None:  # noqa: F811
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    nasty = "x' OR '1'='1'; DROP TABLE orders;--"
    order = _order(1, transaction_id=nasty, user_id=nasty, category="<script>alert(1)</script>")
    assert client.post("/v1/orders/score", json=order, headers={"X-API-Key": key}).status_code == 200
    assert client.post("/v1/orders/score", json=_order(2), headers={"X-API-Key": key}).status_code == 200
    from urllib.parse import quote

    got = client.get(f"/v1/orders/{quote(nasty, safe='')}", headers=_h(token, ws)).json()
    assert got["user_id"] == nasty and got["order"]["category"] == "<script>alert(1)</script>"
    assert len(client.get("/v1/orders", headers=_h(token, ws)).json()["orders"]) == 2
    # Filters only take known values.
    assert client.get("/v1/orders?decision=approve' OR 1=1--", headers=_h(token, ws)).status_code == 422


def test_order_ids_with_slashes_work_end_to_end(client: TestClient) -> None:  # noqa: F811
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    assert client.post("/v1/orders/score", json=_order(1, transaction_id="INV/2026/001"), headers={"X-API-Key": key}).status_code == 200
    assert client.get("/v1/orders/INV%2F2026%2F001", headers=_h(token, ws)).json()["transaction_id"] == "INV/2026/001"
    r = client.post("/v1/orders/INV%2F2026%2F001/outcome", json={"outcome": "legit"}, headers={"X-API-Key": key})
    assert r.status_code == 200 and r.json()["outcome"] == "legit"


def test_secrets_are_never_stored_or_shown_in_plain(client: TestClient, tmp_path: Path) -> None:  # noqa: F811
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": key})
    listed = client.get(f"/v1/workspaces/{ws}/api-keys", headers=_h(token)).text
    assert key not in listed and key[:10] in listed
    control = b"".join(p.read_bytes() for p in tmp_path.glob("control.db*"))
    for secret in (key.encode(), token.encode(), PASSWORD.encode()):
        assert secret not in control
    orders_db = next((tmp_path / "workspaces").rglob("orders.db"))
    with sqlite3.connect(orders_db) as conn:
        payload = conn.execute("SELECT payload FROM orders").fetchone()[0]
    assert "+2348" not in payload and "Allen Avenue" not in payload
    detail = client.get("/v1/orders/T00001", headers=_h(token, ws)).json()["order"]
    assert detail["phone_number"] == "on file" and detail["delivery_address"] == "on file"


def test_every_response_carries_the_safety_headers_and_no_cors(client: TestClient) -> None:  # noqa: F811
    token, ws = _signup(client, "ada@b.co")
    for path, headers in (("/health", {}), ("/v1/me", _h(token)), ("/v1/me", {}), ("/app/", {})):
        r = client.get(path, headers={**headers, "Origin": "https://evil.example"})
        assert r.headers["x-content-type-options"] == "nosniff", path
        assert r.headers["x-frame-options"] == "DENY", path
        assert r.headers["referrer-policy"] == "no-referrer", path
        assert "access-control-allow-origin" not in r.headers, path
        if path.startswith("/v1/"):
            assert r.headers["cache-control"] == "no-store", path
    pre = client.options("/v1/orders/score", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in pre.headers


def test_suspending_a_business_stops_its_keys_and_people(client: TestClient) -> None:  # noqa: F811
    admin, _ = _signup(client, "admin@b.co", "Moniguard")
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    assert client.post(f"/v1/admin/workspaces/{ws}/suspend", json={"suspended": True}, headers=_h(admin)).status_code == 200
    assert client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": key}).status_code == 403
    assert client.get("/v1/orders", headers=_h(token, ws)).status_code == 403
    entries = client.get("/v1/admin/audit", headers=_h(admin)).json()["entries"]
    assert any(e["action"] == "workspace.suspend" for e in entries)


def test_errors_do_not_leak_internals(client: TestClient) -> None:  # noqa: F811
    token, ws = _signup(client, "ada@b.co")
    for r in (client.get("/v1/orders/nope", headers=_h(token, ws)), client.get("/v1/nothing-here"),
              client.post("/v1/auth/login", json={"email": "ada@b.co", "password": "wrong guess here"})):
        text = r.text.lower()
        for leak in ("traceback", "sqlite", "select ", "file \"", "/home/", "scrypt"):
            assert leak not in text, (r.request.url, leak)
