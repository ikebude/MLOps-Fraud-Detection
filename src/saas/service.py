"""Moniguard as a service: merchants sign up, send orders, and work the risky ones.

Run locally:
    uvicorn src.saas.service:app --reload --port 8000

Merchants authenticate in one of two ways:
- their own systems send an API key (X-API-Key: mgk_...), which belongs to one merchant workspace;
- people sign in and send Authorization: Bearer <session> plus X-Workspace-Id.

Every order is stored in that merchant's own history, and scored together with that merchant's
earlier related orders (see history.py). Nothing is shared between merchants.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import sqlite3
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Dict, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from src.saas import billing, ladder, legal, mail, ngdata, ratelimit, reqctx
from src.saas.accounts import API_KEY_PREFIX, MAX_NAME_LEN, MAX_PASSWORD_LEN, ROLES, AccountError, User
from src.saas.bodylimit import BodySizeLimit
from src.saas.orders import Order, to_payload
from src.saas.reasons import with_labels
from src.saas.workspaces import forget_store, get_control_plane, get_scorer, get_store, hash_key, workspace_dir

# The interactive API pages are for developers; on a live server they only show attackers the map.
_PRODUCTION = os.getenv("MONIGUARD_ENV", "").strip().lower() == "production"
app = FastAPI(
    title="Moniguard API",
    description="Fraud scores and next steps for pay-on-delivery orders, one merchant workspace per business.",
    version="3.1.0",
    docs_url=None if _PRODUCTION else "/docs",
    redoc_url=None if _PRODUCTION else "/redoc",
    openapi_url=None if _PRODUCTION else "/openapi.json",
)

LEGAL = legal.Legal(
    prefix="MONIGUARD",
    product="Moniguard",
    what_it_does=(
        "Moniguard scores each order a shop sends it for the risk of fraud or a failed pay-on-delivery, and says "
        "what to do next: approve, confirm on WhatsApp, ask for the delivery fee or a deposit first, ask for payment "
        "before dispatch, or block. The shop decides; Moniguard never cancels an order itself."
    ),
    data_kept=[
        "Account details: your email address, a one-way hash of your password, and when and where you signed in.",
        "Orders your shop sends: order and customer ids, amounts, times, device and payment details, and the "
        "score, reasons and next step. Phone numbers and delivery addresses are kept only as keyed hashes, so we "
        "can tell when two orders share one but cannot read it. Age and gender are not used or kept.",
        "What happened next, as your team records it: reviews, delivery results, transfer checks and outcomes.",
        "Billing: your plan, payments and Paystack references. Card details go to Paystack and never reach us.",
        "An activity log of important actions, with the address and browser they came from.",
    ],
    processors=[
        "Paystack (Nigeria) takes payments.",
        "Our email provider delivers sign-in, invitation and reminder emails.",
        "Our hosting provider runs the server and stores the backups.",
        "Customer lists are never shared between shops: each shop's orders are kept apart and hashed with its own key.",
    ],
    public_url_env="MONIGUARD_PUBLIC_URL",
)
app.add_middleware(BodySizeLimit, max_bytes=256_000, large_paths=("/v1/orders/import",), large_max_bytes=10_000_000)

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
_bearer = HTTPBearer(auto_error=False)

DEFAULT_THRESHOLDS = {"review": 300, "block": 700}

WEB_DIR = Path(__file__).resolve().parents[2] / "web"
APP_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


@app.middleware("http")
async def _security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
    request_id = reqctx.new_request_id(request.headers.get("x-request-id"))
    token = reqctx.set_meta(request_id, ratelimit.client_ip(request), request.headers.get("user-agent"))
    try:
        response = await call_next(request)
    finally:
        reqctx.reset(token)
    # Quote this id when something goes wrong; the server's logs and the activity log carry it too.
    response.headers["X-Request-Id"] = request_id
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if request.url.path.startswith("/app"):
        response.headers["Content-Security-Policy"] = APP_CSP
    elif request.url.path.startswith("/legal/"):
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
    if request.url.path.startswith("/v1/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.get("/", include_in_schema=False)
def _root() -> RedirectResponse:
    return RedirectResponse(url="/app/", status_code=307)


if WEB_DIR.is_dir():
    app.mount("/app", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


@app.exception_handler(AccountError)
def _account_error(_: Request, exc: AccountError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"detail": exc.message})


# ---- Who is asking -------------------------------------------------------------------------


def require_user(creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> User:
    if creds is None or creds.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="Sign in first")
    user = get_control_plane().user_for_session(creds.credentials)
    if user is None:
        raise HTTPException(status_code=401, detail="Session expired or invalid")
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Platform admins only")
    return user


@dataclass(frozen=True)
class Merchant:
    workspace_id: str
    user: Optional[User] = None  # None when an API key is used

    @property
    def role(self) -> str:
        if self.user is None:
            return "api_key"
        return get_control_plane().role_in(self.user, self.workspace_id) or ""


def require_merchant(
    api_key: Optional[str] = Depends(_api_key_header),
    creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
    workspace_header: Optional[str] = Header(default=None, alias="X-Workspace-Id"),
) -> Merchant:
    control = get_control_plane()
    if creds is not None:
        user = require_user(creds)
        if not workspace_header:
            raise HTTPException(status_code=400, detail="Send X-Workspace-Id with a session")
        workspace = control.get_workspace(workspace_header)
        # Same answer for "no such workspace" and "not yours", so ids can't be probed.
        if workspace is None or control.role_in(user, workspace.id) is None:
            raise HTTPException(status_code=404, detail="Workspace not found")
        if workspace.suspended:
            raise HTTPException(status_code=403, detail="Workspace suspended")
        return Merchant(workspace.id, user)
    if api_key and api_key.startswith(API_KEY_PREFIX):
        workspace_id = control.workspace_for_api_key(api_key)
        workspace = control.get_workspace(workspace_id) if workspace_id else None
        if workspace is None:
            raise HTTPException(status_code=401, detail="Invalid or missing API key")
        if workspace.suspended:
            raise HTTPException(status_code=403, detail="Workspace suspended")
        return Merchant(workspace.id)
    raise HTTPException(status_code=401, detail="Send an API key (X-API-Key) or sign in")


def require_person(merchant: Merchant = Depends(require_merchant)) -> Merchant:
    """Review calls are made by named people, so the record shows who decided."""
    if merchant.user is None:
        raise HTTPException(status_code=403, detail="Sign in to review orders; API keys can't")
    return merchant


def _member_role(user: User, workspace_id: str) -> str:
    control = get_control_plane()
    role = control.role_in(user, workspace_id) if control.get_workspace(workspace_id) else None
    if role is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return role


def require_owner(workspace_id: str, user: User) -> None:
    if _member_role(user, workspace_id) != "owner":
        raise HTTPException(status_code=403, detail="Only a workspace owner can do this")


# ---- Scoring --------------------------------------------------------------------------------


class ScoreResult(BaseModel):
    transaction_id: str
    score: int
    probability: float
    decision: str
    reasons: list
    model_version: str
    history_used: bool
    history_orders: int = 0
    duplicate: bool = False
    latency_ms: float
    # What to do next, in plain words (see ladder.py), and whether a transfer must be checked first.
    next_step: Optional[str] = None
    next_step_label: Optional[str] = None
    next_step_why: Optional[str] = None
    confirm_message: Optional[str] = None
    money_check: bool = False
    known_good: bool = False
    failed_deliveries: int = 0


def thresholds_for(workspace_id: str) -> Dict[str, int]:
    return get_store(workspace_id).get_setting("thresholds", DEFAULT_THRESHOLDS)


def ladder_for(workspace_id: str) -> Dict[str, int]:
    saved = get_store(workspace_id).get_setting("ladder", None)
    try:
        return ladder.check_ladder(thresholds_for(workspace_id), saved or ladder.DEFAULT_LADDER)
    except ValueError:
        # Lines moved past the steps: put the steps evenly inside the review band.
        t = thresholds_for(workspace_id)
        span = t["block"] - t["review"]
        return {"delivery_fee": t["review"] + span // 3, "deposit": t["review"] + 2 * span // 3}


def _decide(score: int, thresholds: Dict[str, int]) -> str:
    if score >= thresholds["block"]:
        return "block"
    if score >= thresholds["review"]:
        return "review"
    return "approve"


def _score(workspace_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    store = get_store(workspace_id)
    history = store.history_for(payload)
    try:
        scorer = get_scorer()
    except (FileNotFoundError, KeyError) as exc:
        raise HTTPException(status_code=503, detail="The scoring model isn't available on this server.") from exc
    result = scorer.score(payload, history=history)
    thresholds = thresholds_for(workspace_id)
    result["decision"] = _decide(result["score"], thresholds)
    result["reasons"] = with_labels(result.get("reasons") or [])
    workspace = get_control_plane().get_workspace(workspace_id)
    step = ladder.next_step(result["score"], thresholds, ladder_for(workspace_id), payload,
                            store.customer_record(payload), workspace.name if workspace else "")
    # The two plain rules change where the order goes, not its score.
    if step["known_good"] and result["decision"] == "review":
        result["decision"] = "approve"
    if step["failed_deliveries"] >= ladder.STRIKES and result["decision"] == "approve" and step["next_step"] == "prepay":
        result["decision"] = "review"
    result.update(step)
    store.add(payload, result, history_used=len(history))
    result["history_used"] = bool(history)
    result["history_orders"] = len(history)
    return result


@app.on_event("startup")
def _startup() -> None:
    from src.saas.workspaces import check_secrets

    check_secrets()
    try:
        get_scorer()  # load the model now, so the first order isn't slow
    except (FileNotFoundError, KeyError):
        pass  # /v1/orders/score answers 503 until a model is in place


@app.get("/health")
def health() -> Dict[str, str]:
    return {"status": "ok", "service": "moniguard"}


@app.post("/v1/orders/score", response_model=ScoreResult)
async def score_order(order: Order, request: Request, merchant: Merchant = Depends(require_merchant)) -> Dict[str, Any]:
    """Score one order. Sending the same transaction_id again returns the stored result."""
    ratelimit.enforce(ratelimit.SCORE_IP_LIMIT, ratelimit.client_ip(request))
    ratelimit.enforce(ratelimit.SCORE_WORKSPACE_LIMIT, merchant.workspace_id)
    started = time.perf_counter()
    store = get_store(merchant.workspace_id)
    existing = store.find(order.transaction_id)
    if existing:
        return {**existing, "duplicate": True, "history_orders": 0,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2)}
    payload = to_payload(order, hash_key(merchant.workspace_id))
    # Counted for the plan before scoring; refused with 402 when the month's allowance is used up.
    billing.count_order(get_control_plane(), merchant.workspace_id)
    try:
        result = await run_in_threadpool(_score, merchant.workspace_id, payload)
    except sqlite3.IntegrityError:
        # The same order arrived twice at once; the other request stored it first.
        existing = store.find(order.transaction_id)
        return {**existing, "duplicate": True, "history_orders": 0,  # type: ignore[dict-item]
                "latency_ms": round((time.perf_counter() - started) * 1000, 2)}
    return {
        "transaction_id": order.transaction_id,
        **{k: result[k] for k in ("score", "probability", "decision", "reasons", "model_version",
                                   "history_used", "history_orders", "next_step", "next_step_label", "next_step_why",
                                   "confirm_message", "money_check", "known_good", "failed_deliveries")},
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
    }


class Outcome(BaseModel):
    outcome: str = Field(..., description="fraud or legit")


@app.post("/v1/orders/{transaction_id:path}/outcome")
def record_outcome(transaction_id: str, body: Outcome, merchant: Merchant = Depends(require_merchant)) -> Dict[str, Any]:
    """What really happened: the customer paid (legit), or it was fraud.

    Outcomes show how well your lines are set (Stats and the what-if check) and are kept for a
    future retrained model. Nothing retrains automatically yet."""
    if body.outcome not in ("fraud", "legit"):
        raise HTTPException(status_code=422, detail="outcome must be fraud or legit")
    updated = get_store(merchant.workspace_id).set_outcome(transaction_id, body.outcome)
    if updated is None:
        raise HTTPException(status_code=404, detail="No order with that transaction_id")
    return updated


IMPORT_MAX_ROWS = 50_000


@app.post("/v1/orders/import")
async def import_orders(request: Request, merchant: Merchant = Depends(require_person)) -> Dict[str, Any]:
    """Past orders as CSV, with what happened to them, so scoring knows your customers from day one.

    Needs transaction_id (or order_id), timestamp (or date), user_id (or customer) and amount. Can
    also have phone_number, delivery_address, payment_method, device_id, ip_address, category,
    outcome (fraud or legit) and delivery_status (delivered, refused, no_answer, rescheduled,
    returned). Imported orders are not scored and don't count towards the plan; orders already
    there are skipped.
    """
    import csv
    import io

    raw = await request.body()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise HTTPException(status_code=422, detail="The file is empty")
    start = ngdata.find_header_row(rows)
    header = [h.strip().lower().replace(" ", "_") for h in rows[start]]
    alias = {"order_id": "transaction_id", "order": "transaction_id", "reference": "transaction_id", "date": "timestamp",
             "order_date": "timestamp", "time": "timestamp", "customer": "user_id", "customer_id": "user_id",
             "phone": "phone_number", "address": "delivery_address", "total": "amount", "delivery": "delivery_status"}
    header = [alias.get(h, h) for h in header]
    missing = [c for c in ("transaction_id", "timestamp", "user_id", "amount") if c not in header]
    if missing:
        raise HTTPException(status_code=422, detail="The file needs these columns: " + ", ".join(missing))
    body = [r for r in rows[start + 1:] if any(c.strip() for c in r)]
    if len(body) > IMPORT_MAX_ROWS:
        raise HTTPException(status_code=413, detail=f"Up to {IMPORT_MAX_ROWS:,} orders at a time")
    records = [dict(zip(header, r)) for r in body]
    times = [r.get("timestamp", "") for r in records]
    order, _ = ngdata.date_order(times)
    store = get_store(merchant.workspace_id)
    key = hash_key(merchant.workspace_id)
    added, skipped, problems = 0, 0, []
    allowed = set(Order.model_fields)
    for n, r in enumerate(records, start=start + 2):
        try:
            stamp = r["timestamp"].strip()
            if not re.match(r"^\d{4}-\d{2}-\d{2}T", stamp):
                day = ngdata.parse_date(stamp, order)
                if day is None:
                    raise ValueError(f"can't read the date {stamp!r}")
                stamp = f"{day.isoformat()}T12:00:00"
            fields = {k: v.strip() for k, v in r.items() if k in allowed and v and v.strip()}
            fields.update({"timestamp": stamp, "amount": ngdata.amount(r["amount"])})
            if fields["amount"] is None:
                raise ValueError(f"can't read the amount {r['amount']!r}")
            outcome = (r.get("outcome") or "").strip().lower() or None
            delivery = (r.get("delivery_status") or "").strip().lower().replace(" ", "_") or None
            if outcome not in (None, "fraud", "legit"):
                raise ValueError("outcome must be fraud or legit")
            if delivery not in (None, *ladder.DELIVERY_STATUSES):
                raise ValueError("delivery_status must be one of: " + ", ".join(ladder.DELIVERY_STATUSES))
            payload = to_payload(Order(**fields), key)
        except (ValueError, TypeError) as exc:
            if len(problems) < 20:
                problems.append(f"Line {n}: {str(exc).splitlines()[0][:160]}")
            continue
        if store.find(payload["transaction_id"]):
            skipped += 1
            continue
        store.add(payload, {"decision": None}, imported=True, outcome=outcome, delivery_status=delivery)
        added += 1
    get_control_plane().log(merchant.user, merchant.workspace_id, "orders.import", f"{added} added, {skipped} skipped")  # type: ignore[arg-type]
    return {"added": added, "skipped_existing": skipped, "problems": problems,
            "rows_with_problems": len(records) - added - skipped}


class Delivery(BaseModel):
    status: str = Field(..., description="delivered, refused, no_answer, rescheduled or returned")


@app.post("/v1/orders/{transaction_id:path}/delivery")
def record_delivery(transaction_id: str, body: Delivery, merchant: Merchant = Depends(require_merchant)) -> Dict[str, Any]:
    """How the delivery went. Failed deliveries to a phone count towards its three strikes; two
    delivered orders with none failed make a known good customer."""
    if body.status not in ladder.DELIVERY_STATUSES:
        raise HTTPException(status_code=422, detail="status must be one of: " + ", ".join(ladder.DELIVERY_STATUSES))
    updated = get_store(merchant.workspace_id).set_delivery(transaction_id, body.status)
    if updated is None:
        raise HTTPException(status_code=404, detail="No order with that transaction_id")
    return updated


@app.post("/v1/orders/{transaction_id:path}/money-arrived")
def confirm_money(transaction_id: str, merchant: Merchant = Depends(require_person)) -> Dict[str, Any]:
    """A team member checked the bank account (not a screenshot or SMS) and the transfer is there."""
    store = get_store(merchant.workspace_id)
    updated = store.confirm_payment(transaction_id, merchant.user.id)  # type: ignore[union-attr]
    if updated is None:
        if store.find(transaction_id) is None:
            raise HTTPException(status_code=404, detail="No order with that transaction_id")
        raise HTTPException(status_code=409, detail="That order isn't waiting for a transfer check")
    get_control_plane().log(merchant.user, merchant.workspace_id, "order.money_arrived", transaction_id)  # type: ignore[arg-type]
    return updated


@app.get("/v1/orders")
def list_orders(
    decision: Optional[str] = Query(None, pattern="^(approve|review|block)$"),
    review_status: Optional[str] = Query(None, pattern="^(none|open|approved|rejected)$"),
    outcome: Optional[str] = Query(None, pattern="^(fraud|legit|none)$"),
    before_id: Optional[int] = Query(None, ge=1),
    limit: int = Query(50, ge=1, le=200),
    awaiting_money: bool = Query(False, description="Only transfer orders whose money hasn't been checked"),
    merchant: Merchant = Depends(require_merchant),
) -> Dict[str, Any]:
    return get_store(merchant.workspace_id).list(decision, review_status, outcome, before_id, limit, awaiting_money)


@app.get("/v1/orders/{transaction_id:path}")
def get_order(transaction_id: str, merchant: Merchant = Depends(require_merchant)) -> Dict[str, Any]:
    order = get_store(merchant.workspace_id).find(transaction_id)
    if order is None:
        raise HTTPException(status_code=404, detail="No order with that transaction_id")
    return order


@app.get("/v1/review-queue")
def review_queue(limit: int = Query(50, ge=1, le=200), merchant: Merchant = Depends(require_merchant)) -> Dict[str, Any]:
    return get_store(merchant.workspace_id).list(review_status="open", limit=limit)


class ReviewCall(BaseModel):
    action: str = Field(..., description="approve or reject")
    note: Optional[str] = Field(default=None, max_length=500)


@app.post("/v1/orders/{transaction_id:path}/review")
def review_order(transaction_id: str, body: ReviewCall, merchant: Merchant = Depends(require_person)) -> Dict[str, Any]:
    if body.action not in ("approve", "reject"):
        raise HTTPException(status_code=422, detail="action must be approve or reject")
    store = get_store(merchant.workspace_id)
    updated = store.review(transaction_id, body.action == "approve", merchant.user.id, body.note)  # type: ignore[union-attr]
    if updated is None:
        if store.find(transaction_id) is None:
            raise HTTPException(status_code=404, detail="No order with that transaction_id")
        raise HTTPException(status_code=409, detail="That order isn't waiting for review")
    get_control_plane().log(merchant.user, merchant.workspace_id, f"order.review_{body.action}", transaction_id)  # type: ignore[arg-type]
    return updated


@app.get("/v1/stats")
def stats(days: int = Query(30, ge=1, le=365), merchant: Merchant = Depends(require_merchant)) -> Dict[str, Any]:
    out = get_store(merchant.workspace_id).stats(days)
    out["thresholds"] = thresholds_for(merchant.workspace_id)
    return out


class Steps(BaseModel):
    delivery_fee: int = Field(..., ge=0, le=1001)
    deposit: int = Field(..., ge=0, le=1001)


class Thresholds(BaseModel):
    review: int = Field(..., ge=0, le=1000)
    block: int = Field(..., ge=1, le=1001)
    steps: Optional[Steps] = Field(default=None, description="Where the pay-on-delivery steps start")


@app.get("/v1/workspaces/{workspace_id}/settings")
def get_settings(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    _member_role(user, workspace_id)
    return {"thresholds": thresholds_for(workspace_id), "steps": ladder_for(workspace_id)}


@app.put("/v1/workspaces/{workspace_id}/settings")
def put_settings(workspace_id: str, body: Thresholds, user: User = Depends(require_user)) -> Dict[str, Any]:
    """Scores at or above `review` go to the review queue; at or above `block` are blocked. In between,
    pay-on-delivery orders are asked to confirm, then pay the delivery fee, then a deposit."""
    require_owner(workspace_id, user)
    if body.review >= body.block:
        raise HTTPException(status_code=422, detail="The review line must be below the block line")
    lines = {"review": body.review, "block": body.block}
    store = get_store(workspace_id)
    if body.steps is not None:
        try:
            store.set_setting("ladder", ladder.check_ladder(lines, body.steps.model_dump()))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
    store.set_setting("thresholds", lines)
    get_control_plane().log(user, workspace_id, "settings.thresholds", f"review {body.review}, block {body.block}")
    return {"thresholds": lines, "steps": ladder_for(workspace_id)}


@app.get("/v1/workspaces/{workspace_id}/what-if")
def what_if(workspace_id: str, review: int = Query(..., ge=0, le=1000), block: int = Query(..., ge=1, le=1001),
            days: int = Query(30, ge=7, le=365), user: User = Depends(require_user)) -> Dict[str, Any]:
    """Before saving new lines: how the last 30 (or more) days would have looked with them."""
    _member_role(user, workspace_id)
    if review >= block:
        raise HTTPException(status_code=422, detail="The review line must be below the block line")
    return get_store(workspace_id).what_if(review, block, days)


# ---- Accounts, workspaces, members, API keys ------------------------------------------------


class SignupRequest(BaseModel):
    email: str = Field(..., max_length=254)
    password: str = Field(..., max_length=MAX_PASSWORD_LEN)
    workspace_name: str = Field(..., max_length=MAX_NAME_LEN * 2)


class LoginRequest(BaseModel):
    email: str = Field(..., max_length=254)
    password: str = Field(..., max_length=MAX_PASSWORD_LEN)


class NameOnly(BaseModel):
    name: str = Field(..., max_length=MAX_NAME_LEN * 2)


class MemberAdd(BaseModel):
    email: str = Field(..., max_length=254)
    role: str


class SuspendRequest(BaseModel):
    suspended: bool


def _user_out(user: User) -> Dict[str, Any]:
    return {"id": user.id, "email": user.email, "is_admin": user.is_admin, "email_verified": user.email_verified}


@app.post("/v1/auth/signup", status_code=201)
def signup(payload: SignupRequest, request: Request) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    import os

    if os.getenv("MONIGUARD_ALLOW_SIGNUP", "1").strip().lower() in {"0", "false", "no"}:
        raise HTTPException(status_code=403, detail="Sign-up is closed on this server")
    control = get_control_plane()
    user, workspace = control.signup(payload.email, payload.password, payload.workspace_name)
    mail.send_email_check(control, user.email, control.request_email_check(user))
    return {
        "token": control.create_session(user),
        "user": _user_out(user),
        "workspace": {"id": workspace.id, "name": workspace.name, "role": "owner"},
    }


@app.post("/v1/auth/login")
def login(payload: LoginRequest, request: Request) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    control = get_control_plane()
    user = control.authenticate(payload.email, payload.password)
    return {"token": control.create_session(user), "user": _user_out(user), "workspaces": control.workspaces_for(user)}


@app.post("/v1/auth/logout", status_code=204)
def logout(creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> None:
    require_user(creds)
    get_control_plane().revoke_session(creds.credentials)  # type: ignore[union-attr]


class ResetRequest(BaseModel):
    email: str = Field(..., max_length=254)


class TokenOnly(BaseModel):
    token: str = Field(..., max_length=200)


class ResetConfirm(BaseModel):
    token: str = Field(..., max_length=200)
    password: str = Field(..., max_length=MAX_PASSWORD_LEN)


class PasswordChange(BaseModel):
    current_password: str = Field(..., max_length=MAX_PASSWORD_LEN)
    new_password: str = Field(..., max_length=MAX_PASSWORD_LEN)


class InviteAccept(BaseModel):
    token: str = Field(..., max_length=200)
    password: Optional[str] = Field(default=None, max_length=MAX_PASSWORD_LEN)


RESET_SENT = "If an account uses that email, a link to reset the password is on its way."


@app.post("/v1/auth/password-reset", status_code=202)
def password_reset_request(payload: ResetRequest, request: Request) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    control = get_control_plane()
    found = control.request_password_reset(payload.email)
    if found:
        mail.send_password_reset(control, *found)
    # Same answer whether or not the account exists.
    return {"detail": RESET_SENT}


@app.post("/v1/auth/password-reset/confirm")
def password_reset_confirm(payload: ResetConfirm, request: Request) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    control = get_control_plane()
    user = control.reset_password(payload.token, payload.password)
    mail.send_password_changed(control, user.email)
    return {"detail": "Your password is changed. Sign in with the new one."}


@app.post("/v1/auth/verify-email", status_code=202)
def verify_email_request(request: Request, user: User = Depends(require_user)) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    if user.email_verified:
        return {"detail": "Your email is already confirmed."}
    control = get_control_plane()
    mail.send_email_check(control, user.email, control.request_email_check(user))
    return {"detail": f"A confirmation link is on its way to {user.email}."}


@app.post("/v1/auth/verify-email/confirm")
def verify_email_confirm(payload: TokenOnly, request: Request) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    email = get_control_plane().confirm_email(payload.token)
    return {"detail": f"Thanks, {email} is confirmed."}


@app.post("/v1/me/password")
def change_password(
    payload: PasswordChange,
    request: Request,
    creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    user = require_user(creds)
    control = get_control_plane()
    control.change_password(user, payload.current_password, payload.new_password, creds.credentials)  # type: ignore[union-attr]
    mail.send_password_changed(control, user.email)
    return {"detail": "Your password is changed. You were signed out on other devices."}


@app.post("/v1/invites/accept")
def accept_invite(payload: InviteAccept, request: Request) -> Dict[str, Any]:
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    control = get_control_plane()
    user, workspace_id, created = control.accept_invite(payload.token, payload.password)
    workspace = control.get_workspace(workspace_id)
    out: Dict[str, Any] = {
        "user": _user_out(user),
        "workspace": {"id": workspace_id, "name": workspace.name if workspace else ""},
        "new_account": created,
    }
    if created:
        out["token"] = control.create_session(user)
    else:
        out["detail"] = "You've joined. Sign in to see the business."
    return out


@app.get("/v1/me")
def me(user: User = Depends(require_user)) -> Dict[str, Any]:
    control = get_control_plane()
    out = _user_out(user)
    out["review_reminders"] = control.wants_digest(user.id)
    return {"user": out, "workspaces": control.workspaces_for(user)}


class Preferences(BaseModel):
    review_reminders: bool


@app.put("/v1/me/preferences")
def set_preferences(payload: Preferences, user: User = Depends(require_user)) -> Dict[str, Any]:
    get_control_plane().set_digest(user, payload.review_reminders)
    return {"review_reminders": payload.review_reminders}


@app.post("/v1/workspaces", status_code=201)
def create_workspace(payload: NameOnly, user: User = Depends(require_user)) -> Dict[str, Any]:
    ws = get_control_plane().create_workspace(user, payload.name)
    return {"id": ws.id, "name": ws.name, "role": "owner"}


@app.get("/v1/workspaces/{workspace_id}/members")
def list_members(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    _member_role(user, workspace_id)
    return {"members": get_control_plane().members(workspace_id)}


@app.post("/v1/workspaces/{workspace_id}/members", status_code=201)
def add_member(workspace_id: str, payload: MemberAdd, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    if payload.role not in ROLES:
        raise HTTPException(status_code=422, detail=f"Role must be one of: {', '.join(ROLES)}")
    control = get_control_plane()
    if payload.email.strip().lower() not in {m["email"] for m in control.members(workspace_id)}:
        billing.check_members(control, workspace_id)
    try:
        added = control.add_member(user, workspace_id, payload.email, payload.role)
        return {"status": "added", **added}
    except AccountError as exc:
        if exc.status != 404:
            raise
    # No account yet: send an invitation instead.
    token = control.invite(user, workspace_id, payload.email, payload.role)
    workspace = control.get_workspace(workspace_id)
    email = payload.email.strip().lower()
    mail.send_invite(control, email, token, workspace.name if workspace else "a business", user.email, payload.role)
    return {"status": "invited", "email": email, "role": payload.role}


@app.get("/v1/workspaces/{workspace_id}/invites")
def list_invites(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    return {"invites": get_control_plane().pending_invites(workspace_id)}


@app.delete("/v1/workspaces/{workspace_id}/invites/{invite_id}", status_code=204)
def cancel_invite(workspace_id: str, invite_id: int, user: User = Depends(require_user)) -> None:
    require_owner(workspace_id, user)
    get_control_plane().cancel_invite(user, workspace_id, invite_id)


@app.delete("/v1/workspaces/{workspace_id}/members/{member_id}", status_code=204)
def remove_member(workspace_id: str, member_id: int, user: User = Depends(require_user)) -> None:
    if member_id != user.id:
        require_owner(workspace_id, user)
    else:
        _member_role(user, workspace_id)
    get_control_plane().remove_member(user, workspace_id, member_id)


@app.get("/v1/workspaces/{workspace_id}/api-keys")
def list_api_keys(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    return {"api_keys": get_control_plane().list_api_keys(workspace_id)}


@app.post("/v1/workspaces/{workspace_id}/api-keys", status_code=201)
def create_api_key(workspace_id: str, payload: NameOnly, user: User = Depends(require_user)) -> Dict[str, Any]:
    """The key is shown once. Only its hash is stored."""
    require_owner(workspace_id, user)
    return get_control_plane().create_api_key(user, workspace_id, payload.name)


@app.delete("/v1/workspaces/{workspace_id}/api-keys/{key_id}", status_code=204)
def revoke_api_key(workspace_id: str, key_id: int, user: User = Depends(require_user)) -> None:
    require_owner(workspace_id, user)
    get_control_plane().revoke_api_key(user, workspace_id, key_id)


@app.get("/v1/workspaces/{workspace_id}/audit")
def workspace_audit(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    return {"entries": get_control_plane().audit_entries(workspace_id)}


@app.get("/v1/admin/workspaces")
def admin_workspaces(_: User = Depends(require_admin)) -> Dict[str, Any]:
    control = get_control_plane()
    rows = control.admin_list_workspaces()
    for row in rows:
        sub = billing.subscription(control, row["id"])
        row["plan"], row["plan_ends"] = sub["plan"], sub["current_period_end"]
        row["orders_this_month"] = billing.orders_used(control, row["id"])
    return {"workspaces": rows}


class PlanGrant(BaseModel):
    plan: str = Field(..., max_length=20)
    days: int = Field(30, ge=0, le=3660)


@app.post("/v1/admin/workspaces/{workspace_id}/plan")
def admin_set_plan(workspace_id: str, payload: PlanGrant, admin: User = Depends(require_admin)) -> Dict[str, Any]:
    """Give a plan by hand (pilots, bank transfers). Recorded in the audit log."""
    return billing.admin_set_plan(get_control_plane(), admin, workspace_id, payload.plan, payload.days)


@app.get("/v1/admin/emails")
def admin_emails(_: User = Depends(require_admin)) -> Dict[str, Any]:
    """Addresses, subjects and status only; bodies hold one-time links."""
    return {"smtp_configured": mail.smtp_configured(), "emails": mail.outbox_status(get_control_plane())}


@app.get("/v1/admin/users")
def admin_users(_: User = Depends(require_admin)) -> Dict[str, Any]:
    return {"users": get_control_plane().admin_list_users()}


@app.post("/v1/admin/workspaces/{workspace_id}/suspend")
def admin_suspend(workspace_id: str, payload: SuspendRequest, admin: User = Depends(require_admin)) -> Dict[str, Any]:
    get_control_plane().set_suspended(admin, workspace_id, payload.suspended)
    return {"id": workspace_id, "suspended": payload.suspended}


@app.get("/v1/admin/audit")
def admin_audit(_: User = Depends(require_admin)) -> Dict[str, Any]:
    return {"entries": get_control_plane().audit_entries()}


# ---- Plans and payments ------------------------------------------------------------------


class CheckoutRequest(BaseModel):
    plan: str = Field(..., max_length=20)
    months: int = Field(1, description="1, 3 or 12; a year costs ten months")


class VerifyRequest(BaseModel):
    reference: str = Field(..., max_length=60)


@app.get("/v1/workspaces/{workspace_id}/billing")
def billing_status(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    role = _member_role(user, workspace_id)
    return billing.status(get_control_plane(), workspace_id, include_payments=role == "owner")


@app.post("/v1/workspaces/{workspace_id}/billing/checkout")
async def billing_checkout(workspace_id: str, payload: CheckoutRequest, user: User = Depends(require_user)) -> Dict[str, Any]:
    """Start a Paystack payment. The browser is sent to Paystack's checkout page to pay."""
    require_owner(workspace_id, user)
    callback = f"{mail.public_url()}/app/#/billing"
    return await run_in_threadpool(
        billing.start_checkout, get_control_plane(), user, workspace_id, payload.plan, callback, payload.months
    )


@app.post("/v1/workspaces/{workspace_id}/billing/verify")
async def billing_verify(workspace_id: str, payload: VerifyRequest, user: User = Depends(require_user)) -> Dict[str, Any]:
    require_owner(workspace_id, user)
    return await run_in_threadpool(billing.verify_payment, get_control_plane(), workspace_id, payload.reference)


@app.post("/v1/billing/paystack/webhook", include_in_schema=False)
async def paystack_webhook(request: Request) -> Dict[str, Any]:
    """Paystack calls this after a payment. The signature proves the call came from Paystack."""
    raw = await request.body()
    ok = await run_in_threadpool(
        billing.handle_webhook, get_control_plane(), raw, request.headers.get("x-paystack-signature", ""),
        request.headers.get("paystack-signature", ""),
    )
    if not ok:
        raise HTTPException(status_code=401, detail="Bad signature")
    return {"received": True}


# ---- Activity as CSV, sign-ins, leaving, legal pages (Dec 2026) ---------------------------


def _csv_safe(value: Any) -> Any:
    """Spreadsheets run cells that start with = + - @; a leading quote keeps them as text."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


@app.get("/v1/workspaces/{workspace_id}/audit.csv")
def workspace_audit_csv(workspace_id: str, user: User = Depends(require_user)) -> Response:
    """The activity log with where each action came from, for an owner's records."""
    require_owner(workspace_id, user)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["time_utc", "user_id", "action", "detail", "ip", "browser", "request_id"])
    for e in get_control_plane().audit_entries(workspace_id=workspace_id, limit=5000):
        when = datetime.fromtimestamp(e["at"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        writer.writerow([when, e["actor_user_id"], e["action"], _csv_safe(e["detail"]), e.get("ip"),
                         _csv_safe(e.get("user_agent")), e.get("request_id")])
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="activity-{workspace_id}.csv"'})


@app.get("/v1/me/sessions")
def my_sessions(creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> Dict[str, Any]:
    user = require_user(creds)
    return {"sessions": get_control_plane().list_sessions(user, creds.credentials)}  # type: ignore[union-attr]


@app.delete("/v1/me/sessions/{session_id}", status_code=204)
def end_my_session(session_id: str, user: User = Depends(require_user)) -> None:
    get_control_plane().end_session(user, session_id)


@app.post("/v1/me/sessions/end-others")
def end_other_sessions(creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer)) -> Dict[str, Any]:
    user = require_user(creds)
    return {"ended": get_control_plane().end_other_sessions(user, creds.credentials)}  # type: ignore[union-attr]


class DeleteAccount(BaseModel):
    password: str = Field(..., max_length=MAX_PASSWORD_LEN)
    confirm: str = Field(..., max_length=20, description="Type DELETE")


class CloseWorkspace(BaseModel):
    confirm_name: str = Field(..., max_length=MAX_NAME_LEN * 2)


def _delete_workspace_data(workspace_id: str) -> None:
    forget_store(workspace_id)
    shutil.rmtree(workspace_dir(workspace_id), ignore_errors=True)


@app.post("/v1/me/delete")
def delete_account(payload: DeleteAccount, request: Request, user: User = Depends(require_user)) -> Dict[str, Any]:
    """Delete the account and every business only this person is in. Asks for the password."""
    ratelimit.enforce(ratelimit.AUTH_LIMIT, ratelimit.client_ip(request))
    control = get_control_plane()
    if payload.confirm != "DELETE":
        raise HTTPException(status_code=422, detail="Type DELETE to confirm")
    if not control.check_password(user, payload.password):
        raise HTTPException(status_code=403, detail="Your password is wrong")
    to_delete, blocked = control.deletion_plan(user)
    if blocked:
        raise HTTPException(status_code=409, detail="Make someone else an owner of these first: " + ", ".join(blocked))
    for ws_id in to_delete:
        _delete_workspace_data(ws_id)
        control.delete_workspace(user, ws_id)
    control.delete_user(user)
    return {"detail": "Your account is deleted.", "workspaces_deleted": len(to_delete)}


@app.post("/v1/workspaces/{workspace_id}/close")
def close_workspace(workspace_id: str, payload: CloseWorkspace, user: User = Depends(require_user)) -> Dict[str, Any]:
    """Delete the business and everything in it. The owner types its name to confirm."""
    require_owner(workspace_id, user)
    control = get_control_plane()
    workspace = control.get_workspace(workspace_id)
    if workspace is None or payload.confirm_name.strip() != workspace.name:
        raise HTTPException(status_code=422, detail="Type the name exactly to close it")
    _delete_workspace_data(workspace_id)
    control.delete_workspace(user, workspace_id)
    return {"detail": f"Closed {workspace.name} and deleted its data."}


@app.get("/legal/{page}", include_in_schema=False)
def _legal_page(page: str) -> HTMLResponse:
    render = {"terms": LEGAL.terms, "privacy": LEGAL.privacy, "refunds": LEGAL.refunds}.get(page)
    if render is None:
        raise HTTPException(status_code=404, detail="Not found")
    return HTMLResponse(render())


@app.get("/.well-known/security.txt", include_in_schema=False)
def _security_txt() -> PlainTextResponse:
    return PlainTextResponse(LEGAL.security_txt())



@app.get("/v1/workspaces/{workspace_id}/export")
def export_workspace(workspace_id: str, user: User = Depends(require_user)) -> Response:
    """Everything this business holds, as a zip: orders and decisions as CSV, settings, people, activity.

    Phones and addresses were only ever stored as keyed hashes, so the file says "on file", not the number.
    """
    require_owner(workspace_id, user)
    control = get_control_plane()
    workspace = control.get_workspace(workspace_id)
    store = get_store(workspace_id)
    cols = ["transaction_id", "txn_time", "user_id", "amount", "score", "decision", "next_step", "model_version",
            "review_status", "review_note", "outcome", "delivery_status", "money_check", "payment_confirmed_at", "imported"]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(cols + ["phone", "address", "payment_method"])
    with store._conn() as conn:
        for r in conn.execute(f"SELECT {', '.join(cols)}, phone_hash, address_hash, payload FROM orders ORDER BY id"):
            method = json.loads(r["payload"]).get("payment_method")
            writer.writerow([_csv_safe(r[c]) for c in cols] + ["on file" if r["phone_hash"] else "",
                            "on file" if r["address_hash"] else "", _csv_safe(method)])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("orders.csv", out.getvalue())
        zf.writestr("business.json", json.dumps({
            "business": {"id": workspace_id, "name": workspace.name if workspace else ""},
            "settings": {"thresholds": thresholds_for(workspace_id), "steps": ladder_for(workspace_id)},
            "members": [{"email": m["email"], "role": m["role"]} for m in control.members(workspace_id)],
            "plan": billing.subscription(control, workspace_id),
            "activity": control.audit_entries(workspace_id=workspace_id, limit=5000),
        }, indent=2, default=str))
    control.log(user, workspace_id, "workspace.export", None)
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="moniguard-{workspace_id}.zip"'})
