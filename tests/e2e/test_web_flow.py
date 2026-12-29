"""Browser test of the merchant web app: sign up, get a key, score orders, review one, mark it.

Runs only where Playwright and its Chromium are installed (the "browser" CI job).
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "correct horse battery"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory):
    tmp = tmp_path_factory.mktemp("e2e")
    os.environ["E2E_TMP"] = str(tmp)
    port = _free_port()
    env = {
        **os.environ,
        "MONIGUARD_CONTROL_DB": str(tmp / "control.db"),
        "MONIGUARD_DATA_DIR": str(tmp / "workspaces"),
        "MONIGUARD_ADMIN_EMAILS": "ada@example.com",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "src.saas.service:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            urllib.request.urlopen(base + "/health", timeout=1)
            break
        except OSError:
            time.sleep(0.5)
    else:
        proc.terminate()
        pytest.fail("server did not start")
    yield base
    proc.terminate()
    proc.wait(timeout=10)


def _post(base: str, path: str, body: dict, headers: dict) -> dict:
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def test_merchant_flow(server: str) -> None:
    base = server
    errors: list[str] = []
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        page.goto(base + "/")
        page.get_by_role("link", name="Create an account").click()
        page.get_by_label("Business name").fill("Ada Gadgets")
        page.get_by_label("Email").fill("ada@example.com")
        page.get_by_label("Password").fill(PASSWORD)
        page.get_by_role("button", name="Create account").click()
        page.get_by_role("heading", name="Get started").wait_for()

        # Send everything to review so the queue has something in it.
        page.get_by_role("link", name="Settings").click()
        page.get_by_label("Review from").fill("0")
        page.get_by_role("button", name="Save lines").click()
        page.get_by_text("Saved. New orders use these lines.").wait_for()

        page.get_by_role("link", name="API keys").click()
        page.get_by_placeholder("For example: Website checkout").fill("Website checkout")
        page.get_by_role("button", name="Create key").click()
        key = page.locator(".key-reveal").inner_text().strip()
        assert key.startswith("mgk_")

        for i in range(3):
            _post(base, "/v1/orders/score", {
                "transaction_id": f"ORD-{i}", "timestamp": f"2026-10-0{i + 1}T12:00:00Z", "user_id": "CUST-7",
                "amount": 45000 + i * 1000, "phone_number": "08031234567", "delivery_address": "12 Allen Avenue, Ikeja",
                "category": "Electronics", "payment_method": "Bank Transfer",
            }, {"X-API-Key": key})

        page.get_by_role("link", name="Check an order").click()
        page.get_by_label("Customer", exact=True).fill("CUST-9")
        page.get_by_label("Amount (₦)").fill("52000")
        page.get_by_label("Category").select_option("Fashion")
        page.get_by_role("button", name="Score this order").click()
        page.get_by_role("heading", name="Why").wait_for()

        page.get_by_role("link", name="Review queue").click()
        page.get_by_role("cell", name="ORD-2").click()
        page.get_by_role("heading", name="Order ORD-2").wait_for()
        page.get_by_label("Note").fill("Called the customer, confirmed")
        page.get_by_role("button", name="Approve, ship it").click()
        page.get_by_text("Approved by reviewer").first.wait_for()
        page.get_by_role("button", name="Customer paid").click()
        page.locator(".badge.ok", has_text="Paid").wait_for()

        page.get_by_role("link", name="Overview").click()
        page.get_by_role("heading", name="How well it's catching fraud").wait_for()
        assert page.locator(".kpi", has_text="Orders checked").locator(".v").inner_text() == "4"

        page.get_by_role("link", name="Plan and billing").click()
        page.get_by_role("progressbar", name="Orders scored").wait_for()
        page.get_by_role("link", name="ada@example.com").click()
        page.get_by_role("heading", name="Your account", exact=True).wait_for()

        page.get_by_role("link", name="Activity").click()
        page.get_by_text("Approved an order").wait_for()
        page.get_by_role("link", name="Admin").click()
        page.get_by_role("heading", name="Businesses").wait_for()
        page.get_by_role("heading", name="Emails").wait_for()

        page.set_viewport_size({"width": 390, "height": 844})
        page.get_by_role("link", name="Orders").click()
        page.get_by_role("heading", name="Orders").wait_for()
        browser.close()
    assert errors == []


def test_forgot_password_link_from_email(server: str) -> None:
    import re
    import sqlite3

    base = server
    _post(base, "/v1/auth/signup", {"email": "bola@example.com", "password": PASSWORD, "workspace_name": "Bola"}, {})
    errors: list[str] = []
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "/app/#/signin")
        page.get_by_role("link", name="Forgot your password?").click()
        page.get_by_role("heading", name="Reset your password").wait_for()
        page.get_by_label("Email").fill("bola@example.com")
        page.get_by_role("button", name="Send reset link").click()
        page.get_by_text("a link to reset the password is on its way").wait_for()

        with sqlite3.connect(Path(os.environ["E2E_TMP"]) / "control.db") as conn:
            body = conn.execute("SELECT body FROM outbox WHERE to_email = ? AND subject LIKE 'Reset%' ORDER BY id DESC",
                                ("bola@example.com",)).fetchone()[0]
        token = re.search(r"#reset=([A-Za-z0-9_\-]+)", body).group(1)
        page.goto(base + f"/app/#reset={token}")
        page.wait_for_url("**#/reset")
        assert token not in page.url
        page.get_by_label("New password").fill("a brand new passphrase")
        page.get_by_role("button", name="Save new password").click()
        page.get_by_text("Your password is changed").wait_for()

        page.goto(base + "/app/#/signin")
        page.get_by_label("Email").fill("bola@example.com")
        page.get_by_label("Password").fill("a brand new passphrase")
        page.get_by_role("button", name="Sign in").click()
        page.get_by_role("heading", name="Get started").wait_for()
        browser.close()
    assert errors == []
