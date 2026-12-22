"""The merchant web app: served safely, and the reasons it shows are in plain words."""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from test_saas_service import _h, _key, _order, _signup, client  # noqa: F401  (client is a fixture)

WEB = Path(__file__).resolve().parents[1] / "web"


def test_root_sends_people_to_the_app(client: TestClient) -> None:  # noqa: F811
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/app/"


def test_app_is_served_with_a_strict_content_policy(client: TestClient) -> None:  # noqa: F811
    r = client.get("/app/")
    assert r.status_code == 200 and "<title>Moniguard</title>" in r.text
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp
    for name in ("app.js", "dom.js", "api.js", "styles.css", "favicon.svg"):
        assert client.get(f"/app/{name}").status_code == 200, name


def test_pages_have_no_inline_code_and_never_write_html() -> None:
    html = (WEB / "index.html").read_text()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html), "inline script"
    assert "style=" not in html and "<style" not in html
    for js in WEB.glob("*.js"):
        text = js.read_text()
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            assert banned not in text, f"{banned} in {js.name}"
        assert ".style." not in text and "setAttribute(\"style\"" not in text, f"inline style in {js.name}"


def test_every_class_the_app_uses_for_widths_exists_in_the_stylesheet() -> None:
    css = (WEB / "styles.css").read_text()
    for prefix in ("w", "l"):
        for n in range(0, 101, 5):
            assert f".{prefix}-{n} " in css or f".{prefix}-{n}{{" in css.replace(" {", "{"), f"{prefix}-{n}"


def test_scores_come_with_reasons_in_plain_words(client: TestClient) -> None:  # noqa: F811
    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    out = client.post("/v1/orders/score", json=_order(1), headers={"X-API-Key": key}).json()
    assert out["reasons"], out
    for reason in out["reasons"]:
        assert reason["label"] and "_" not in reason["label"]
    stored = client.get("/v1/orders/T00001", headers=_h(token, ws)).json()
    assert stored["reasons"] == out["reasons"]


def test_a_person_can_score_an_order_by_hand_with_a_session(client: TestClient) -> None:  # noqa: F811
    token, ws = _signup(client, "ada@b.co")
    body = {"transaction_id": "WA-1", "timestamp": "2026-10-05T12:00:00Z", "user_id": "08031234567",
            "amount": 52000, "phone_number": "08031234567", "delivery_address": "4 Ojuelegba Road",
            "category": "Electronics", "payment_method": "Bank Transfer", "quantity": 2}
    r = client.post("/v1/orders/score", json=body, headers=_h(token, ws))
    assert r.status_code == 200, r.text
    assert client.post("/v1/orders/score", json=body, headers=_h(token)).status_code in (400, 401, 403, 422)


def test_label_falls_back_for_a_new_feature() -> None:
    from src.saas.reasons import LABELS, label

    assert label("brand_new_signal") == "Brand new signal"
    for name, text in LABELS.items():
        assert text and text[0].isupper() and "_" not in text, name


def test_every_page_the_router_calls_is_defined() -> None:
    js = (WEB / "app.js").read_text()
    called = set(re.findall(r"\b(\w+Page)\(", js)) - {"publicPage"}  # publicPage holds one of them
    defined = set(re.findall(r"function (\w+Page)\(", js))
    assert called and called <= defined, called - defined
