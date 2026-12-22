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

import sqlite3
import time
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Dict, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from src.saas import ratelimit
from src.saas.accounts import API_KEY_PREFIX, MAX_NAME_LEN, MAX_PASSWORD_LEN, ROLES, AccountError, User
from src.saas.bodylimit import BodySizeLimit
from src.saas.orders import Order, to_payload
from src.saas.reasons import with_labels
from src.saas.workspaces import get_control_plane, get_scorer, get_store, hash_key

app = FastAPI(
    title="Moniguard API",
    description="Fraud scores for pay-on-delivery orders, one merchant workspace per business.",
    version="3.0.0",
)
app.add_middleware(BodySizeLimit, max_bytes=256_000)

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
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if request.url.path.startswith("/app"):
        response.headers["Content-Security-Policy"] = APP_CSP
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


def thresholds_for(workspace_id: str) -> Dict[str, int]:
    return get_store(workspace_id).get_setting("thresholds", DEFAULT_THRESHOLDS)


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
    result["decision"] = _decide(result["score"], thresholds_for(workspace_id))
    result["reasons"] = with_labels(result.get("reasons") or [])
    store.add(payload, result, history_used=len(history))
    result["history_used"] = bool(history)
    result["history_orders"] = len(history)
    return result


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
                                   "history_used", "history_orders")},
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
    }


class Outcome(BaseModel):
    outcome: str = Field(..., description="fraud or legit")


@app.post("/v1/orders/{transaction_id:path}/outcome")
def record_outcome(transaction_id: str, body: Outcome, merchant: Merchant = Depends(require_merchant)) -> Dict[str, Any]:
    """What really happened: the customer paid (legit), or it was fraud. Feeds retraining."""
    if body.outcome not in ("fraud", "legit"):
        raise HTTPException(status_code=422, detail="outcome must be fraud or legit")
    updated = get_store(merchant.workspace_id).set_outcome(transaction_id, body.outcome)
    if updated is None:
        raise HTTPException(status_code=404, detail="No order with that transaction_id")
    return updated


@app.get("/v1/orders")
def list_orders(
    decision: Optional[str] = Query(None, pattern="^(approve|review|block)$"),
    review_status: Optional[str] = Query(None, pattern="^(none|open|approved|rejected)$"),
    outcome: Optional[str] = Query(None, pattern="^(fraud|legit|none)$"),
    before_id: Optional[int] = Query(None, ge=1),
    limit: int = Query(50, ge=1, le=200),
    merchant: Merchant = Depends(require_merchant),
) -> Dict[str, Any]:
    return get_store(merchant.workspace_id).list(decision, review_status, outcome, before_id, limit)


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


class Thresholds(BaseModel):
    review: int = Field(..., ge=0, le=1000)
    block: int = Field(..., ge=1, le=1001)


@app.get("/v1/workspaces/{workspace_id}/settings")
def get_settings(workspace_id: str, user: User = Depends(require_user)) -> Dict[str, Any]:
    _member_role(user, workspace_id)
    return {"thresholds": thresholds_for(workspace_id)}


@app.put("/v1/workspaces/{workspace_id}/settings")
def put_settings(workspace_id: str, body: Thresholds, user: User = Depends(require_user)) -> Dict[str, Any]:
    """Scores at or above `review` go to the review queue; at or above `block` are blocked."""
    require_owner(workspace_id, user)
    if body.review >= body.block:
        raise HTTPException(status_code=422, detail="The review line must be below the block line")
    get_store(workspace_id).set_setting("thresholds", {"review": body.review, "block": body.block})
    get_control_plane().log(user, workspace_id, "settings.thresholds", f"review {body.review}, block {body.block}")
    return {"thresholds": {"review": body.review, "block": body.block}}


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


@app.get("/v1/me")
def me(user: User = Depends(require_user)) -> Dict[str, Any]:
    return {"user": _user_out(user), "workspaces": get_control_plane().workspaces_for(user)}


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
    return get_control_plane().add_member(user, workspace_id, payload.email, payload.role)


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
    return {"workspaces": get_control_plane().admin_list_workspaces()}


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
