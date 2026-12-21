"""What a merchant sends for one order, and how it is cleaned before scoring and storage.

The model was trained on the synthetic generator's fields (producer/main.py). A merchant sends the
same shape; fields the model doesn't need (name, email) are not accepted, and phone numbers and
delivery addresses are stored only as keyed hashes. The features use them only to tell whether two
orders share a phone or an address, which a hash preserves, so the raw values never need keeping.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

ACCOUNT_STATUSES = {"active", "suspended", "new", "verified"}
ACTIONS = {"login", "browse", "add_to_cart", "purchase", "view_product"}
PAYMENT_STATUSES = {"success", "failed", "pending"}
REFUND_STATUSES = {"none", "requested", "approved", "completed", "denied"}
DEVICE_TYPES = {"Mobile", "Desktop", "Tablet"}

_ID = Field(..., min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$")  # no control characters
_TEXT = Field(default=None, max_length=200)


def to_utc_iso(value: str) -> str:
    """Parse an ISO 8601 time (a trailing Z is fine) and return it in UTC, to the second."""
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("must be an ISO 8601 date and time, such as 2026-12-21T10:30:00+01:00") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat()


class Order(BaseModel):
    """One order to score. Only transaction_id, timestamp, user_id and amount are required."""

    model_config = ConfigDict(extra="forbid")

    transaction_id: str = _ID
    timestamp: str = Field(..., description="When the order was placed, ISO 8601")
    user_id: str = _ID
    amount: float = Field(..., ge=0, le=1e10, description="Order total in naira")

    registration_date: Optional[str] = Field(default=None, description="When the customer's account was created")
    account_status: str = "active"
    age: Optional[int] = Field(default=None, ge=0, le=120)
    gender: Optional[str] = Field(default=None, max_length=20)
    action: str = "purchase"
    device_id: Optional[str] = _TEXT
    device_type: str = "Mobile"
    browser: Optional[str] = Field(default=None, max_length=60)
    ip_address: Optional[str] = Field(default=None, max_length=45)
    phone_number: Optional[str] = Field(default=None, max_length=30)
    delivery_address: Optional[str] = Field(default=None, max_length=400)
    location: Optional[str] = Field(default=None, max_length=100)
    country: str = Field(default="Nigeria", max_length=60)
    session_duration: int = Field(default=120, ge=0, le=86400)
    product_id: Optional[str] = _TEXT
    category: Optional[str] = Field(default=None, max_length=100)
    price: Optional[float] = Field(default=None, ge=0, le=1e10)
    discount: float = Field(default=0, ge=0, le=100)
    vendor_id: Optional[str] = _TEXT
    quantity: int = Field(default=1, ge=1, le=100000)
    payment_method: Optional[str] = Field(default=None, max_length=60)
    payment_status: str = "success"
    return_request: bool = False
    refund_status: str = "none"

    @field_validator("timestamp", "registration_date")
    @classmethod
    def _iso(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else to_utc_iso(value)

    @field_validator("account_status")
    @classmethod
    def _status(cls, value: str) -> str:
        return _one_of(value, ACCOUNT_STATUSES, "account_status")

    @field_validator("action")
    @classmethod
    def _action(cls, value: str) -> str:
        return _one_of(value, ACTIONS, "action")

    @field_validator("payment_status")
    @classmethod
    def _payment(cls, value: str) -> str:
        return _one_of(value, PAYMENT_STATUSES, "payment_status")

    @field_validator("refund_status")
    @classmethod
    def _refund(cls, value: str) -> str:
        return _one_of(value, REFUND_STATUSES, "refund_status")

    @field_validator("device_type")
    @classmethod
    def _device(cls, value: str) -> str:
        return _one_of(value, DEVICE_TYPES, "device_type")


def _one_of(value: str, allowed: set, name: str) -> str:
    if value not in allowed:
        raise ValueError(f"{name} must be one of: {', '.join(sorted(allowed))}")
    return value


def keyed_hash(value: Optional[str], key: bytes) -> Optional[str]:
    if value is None or not str(value).strip():
        return None
    normalised = " ".join(str(value).lower().split())
    return hmac.new(key, normalised.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def to_payload(order: Order, hash_key: bytes) -> Dict[str, Any]:
    """The cleaned record that is scored and stored: hashed phone and address, sensible defaults."""
    data = order.model_dump()
    data["phone_number"] = keyed_hash(data["phone_number"], hash_key)
    data["delivery_address"] = keyed_hash(data["delivery_address"], hash_key)
    if data["registration_date"] is None:
        # Unknown sign-up date: treat the account as a year old rather than brand new, so a missing
        # field doesn't by itself make an order look risky.
        stamp = datetime.fromisoformat(data["timestamp"])
        data["registration_date"] = stamp.replace(year=stamp.year - 1).isoformat() if not (
            stamp.month == 2 and stamp.day == 29) else stamp.replace(year=stamp.year - 1, day=28).isoformat()
    if data["price"] is None:
        data["price"] = round(data["amount"] / max(1, data["quantity"]), 2)
    # Missing identifiers stay empty (they then match no other order); missing categories become
    # "unknown", which the model's encoder treats as an unseen value.
    for key in ("category", "payment_method", "browser", "location", "gender"):
        if data[key] is None:
            data[key] = "unknown"
    if data["age"] is None:
        data["age"] = 30
    data["order_id"] = data["transaction_id"]
    return data
