"""The features of one order, computed straight from its history: the fast path for live scoring.

`FeatureEngineer.engineer_features` computes every feature for every row of a frame. Live scoring
only needs one row (the new order), but the frame is that order plus a few thousand earlier ones,
so most of the work was spent on rows nobody looks at: about 300 ms an order.

`target_features` gives the same values for one row by looking only at the rows that share its
customer, device, IP, phone, address, category, vendor, product or country, plus a handful of
frame-wide statistics. tests/test_target_features.py checks, on many random frames, that every
model input equals what `engineer_features` produces for that row.

Assumption, true for live scoring: every other row of this order's customer is strictly earlier
than it (the history store only returns orders placed before the one being scored).
"""

from __future__ import annotations

from typing import Any, Dict, Hashable

import numpy as np
import pandas as pd

TRUSTED_BROWSERS = ("Chrome", "Firefox", "Safari", "Edge")
REFUND_SEVERITY = {"none": 0, "requested": 0.3, "approved": 0.6, "completed": 0.8, "denied": 0.2}


def _is_missing(value: Any) -> bool:
    return value is None or (isinstance(value, float) and np.isnan(value)) or value is pd.NaT


def _same(df: pd.DataFrame, column: str, value: Hashable) -> pd.Series:
    """Rows in the same group as the target for `column`. pandas groupby drops missing keys."""
    return df[column] == value


def _str(value: Any) -> str:
    return "" if _is_missing(value) else str(value)


def target_features(frame: pd.DataFrame, pos: int) -> Dict[str, Any]:
    """Features for the row at integer position `pos` of `frame` (raw columns as in engineer_features)."""
    df = frame.copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df["registration_date"] = pd.to_datetime(df["registration_date"])
    t = df.iloc[pos]
    out: Dict[str, Any] = t.to_dict()
    nan = np.nan
    n = len(df)

    user = t["user_id"]
    user_rows = df[_same(df, "user_id", user)] if not _is_missing(user) else df.iloc[0:0]
    has_user = not _is_missing(user)

    # ---- amount ----------------------------------------------------------------------------
    age = (t["timestamp"] - t["registration_date"]).total_seconds() / 86400 if not pd.isna(t["registration_date"]) else nan
    out["account_age_days"] = max(age, 0) if not np.isnan(age) else nan
    amounts = df["amount"].astype(float)
    amount = float(t["amount"])
    out["amount_zscore"] = (amount - amounts.mean()) / (amounts.std() + 1e-6)
    less = float((amounts < amount).sum())
    equal = float((amounts == amount).sum())
    out["amount_percentile"] = (less + (equal + 1) / 2) / n
    out["is_high_value"] = int(amount > amounts.quantile(0.90))
    user_mean = float(user_rows["amount"].mean()) if has_user else nan
    out["amount_to_user_avg_ratio"] = amount / (user_mean + 1)
    cat = t["category"]
    cat_rows = df[_same(df, "category", cat)] if not _is_missing(cat) else None
    cat_mean = float(cat_rows["amount"].mean()) if cat_rows is not None else nan
    out["amount_to_category_avg_ratio"] = amount / (cat_mean + 1)
    session = float(t["session_duration"])
    out["session_amount_ratio"] = session / (amount / 1000 + 1)
    s25 = df["session_duration"].quantile(0.25)
    out["is_short_session"] = int(session < (s25 if pd.notnull(s25) else 30))
    out["high_value_short_session"] = int(out["is_high_value"] & out["is_short_session"])
    out["fraud_risk_composite"] = float(np.clip(
        np.clip(out["amount_zscore"], -3, 3) / 6 * 0.4 + out["is_high_value"] * 0.3 + out["is_short_session"] * 0.2
        + float(t["payment_status"] == "failed") * 0.1, 0, 1))

    count = float(user_rows["transaction_id"].count()) if has_user else nan
    total = float(user_rows["amount"].sum()) if has_user else nan
    out["user_transaction_count"] = count
    out["user_total_amount"] = total
    out["user_avg_transaction"] = total / (count + 1)
    out["is_bulk_purchase"] = int(t["quantity"] >= 3)
    hour = int(t["timestamp"].hour)
    out["hour_of_day"] = hour

    # ---- identity --------------------------------------------------------------------------
    mismatch = 0.0
    if not np.isnan(out["account_age_days"]) and out["account_age_days"] < 7:
        mismatch += 0.3
    if t["account_status"] == "new":
        mismatch += 0.2
    out["identity_mismatch_score"] = float(np.clip(mismatch, 0, 1))
    verify = {"verified": 0.95, "new": 0.3, "suspended": 0.1}.get(t["account_status"], 0.7)
    out["identity_verification_score"] = verify
    out["identity_confidence_score"] = verify * 0.6 + (1 - out["identity_mismatch_score"]) * 0.4

    # ---- device ----------------------------------------------------------------------------
    device = t["device_id"]
    if _is_missing(device):
        device_users = nan
        users_on_device = 1.0
    else:
        device_users = float(df.loc[_same(df, "device_id", device), "user_id"].nunique())
        users_on_device = device_users
    out["device_fingerprint_score"] = 1 - float(np.clip(users_on_device - 1, 0, 10)) / 10
    emulator = t["device_type"] == "Mobile" and (
        any(w in _str(device).lower() for w in ("emu", "emulator", "android")) or "android" in _str(t["browser"]).lower())
    out["android_emulator_detection"] = int(emulator)
    out["browser_integrity_score"] = float(t["browser"] in TRUSTED_BROWSERS)
    out["device_trust_score"] = (out["device_fingerprint_score"] * 0.5 + (1 - out["android_emulator_detection"]) * 0.3
                                 + out["browser_integrity_score"] * 0.2)
    out["device_change_rate"] = (user_rows["device_id"].nunique() / len(user_rows)) if has_user else nan

    # ---- location --------------------------------------------------------------------------
    ip = _str(t["ip_address"])
    ip_risk = (0.5 if ip.startswith("100.") else 0.0) + (0.5 if ip.startswith("200.") else 0.0)
    out["ip_risk_score"] = float(np.clip(ip_risk, 0, 1))
    out["proxy_detection_flag"] = int(out["ip_risk_score"] > 0.6)
    out["vpn_usage_flag"] = int(out["ip_risk_score"] > 0.4)

    # ---- payment ---------------------------------------------------------------------------
    failed_ratio = float((user_rows["payment_status"] == "failed").sum() / len(user_rows)) if has_user else 0.0
    out["failed_payment_ratio"] = failed_ratio
    out["current_order_value_ratio"] = out["amount_to_user_avg_ratio"]
    methods = float(user_rows["payment_method"].nunique()) if has_user else nan
    out["payment_method_anomaly"] = int(methods > 3) if not np.isnan(methods) else 0
    out["payment_anomaly_score"] = (failed_ratio * 0.4 + float(out["current_order_value_ratio"] > 3) * 0.3
                                    + out["payment_method_anomaly"] * 0.3)
    out["payment_status_risk"] = int(t["payment_status"] in ("failed", "pending"))

    # ---- network ---------------------------------------------------------------------------
    raw_ip = t["ip_address"]
    ip_users = nan if _is_missing(raw_ip) else float(df.loc[_same(df, "ip_address", raw_ip), "user_id"].nunique())
    ring = (not np.isnan(ip_users) and ip_users > 5) or (not np.isnan(device_users) and device_users > 3)
    out["fraud_ring_score"] = float(ring) * 0.7
    out["vendor_risk_score"] = 0.0
    rep = {"verified": 0.9, "new": 0.4, "suspended": 0.1}.get(t["account_status"], 0.7)
    out["user_reputation_score"] = float(np.clip(rep - failed_ratio * 0.3, 0, 1))
    out["shared_ip_count"] = ip_users
    phone = t["phone_number"]
    out["shared_phone_number_count"] = nan if _is_missing(phone) else float(
        df.loc[_same(df, "phone_number", phone), "user_id"].nunique())

    # ---- behaviour -------------------------------------------------------------------------
    is_night = int(hour >= 22 or hour <= 5)
    hours = df["timestamp"].dt.hour
    median_hour = float(hours[user_rows.index].median()) if has_user else nan
    if np.isnan(median_hour):
        median_hour = float(hours.median())
    out["activity_timing_score"] = float(np.clip(is_night * 0.6 + min(abs(hour - median_hour) / 12, 1) * 0.4, 0, 1))
    out["anomaly_frequency_score"] = (float(count > 10) * 0.4 if not np.isnan(count) else 0.0) \
        + float(amount > 100000) * 0.3 + float(out["is_short_session"]) * 0.3
    out["behavioral_consistency_score"] = 1 - out["anomaly_frequency_score"]
    out["session_behavior_score"] = 1 - (float(out["is_short_session"]) * 0.5 + float(t["action"] == "purchase") * 0.3)

    # ---- product and price -----------------------------------------------------------------
    price = float(t["price"]) if not _is_missing(t["price"]) else nan
    cat_price = float(cat_rows["price"].astype(float).mean()) if cat_rows is not None else nan
    out["product_price_anomaly_score"] = float(np.clip(abs(price / (cat_price + 1) - 1), 0, 2)) / 2 \
        if not (np.isnan(price) or np.isnan(cat_price)) else nan

    # ---- address ---------------------------------------------------------------------------
    out["address_reuse_rate"] = (1 - user_rows["delivery_address"].nunique() / len(user_rows)) if has_user else nan
    address = t["delivery_address"]
    out["shared_address_count"] = nan if _is_missing(address) else float(
        df.loc[_same(df, "delivery_address", address), "user_id"].nunique())

    # ---- delivery and refunds --------------------------------------------------------------
    returns = user_rows["return_request"].astype(float) if has_user else None
    refund_rate = float(returns.mean()) if returns is not None and len(returns) else nan
    out["refund_abuse_score"] = 0.0 if np.isnan(refund_rate) else refund_rate
    out["failed_delivery_pattern"] = int(t["payment_status"] == "failed" and t["action"] == "purchase")
    if has_user:
        purchases = int((user_rows["action"] == "purchase").sum())
        refunds = int((user_rows["return_request"] == True).sum())  # noqa: E712  (same test as engineer_features)
        out["refund_to_purchase_ratio"] = refunds / purchases if purchases and refunds else 0.0
        disputes = ((user_rows["return_request"] == True)  # noqa: E712
                    & user_rows["refund_status"].isin(["requested", "approved"])).astype(float)
        out["delivery_dispute_rate"] = float(disputes.mean())
    else:
        out["refund_to_purchase_ratio"] = 0.0
        out["delivery_dispute_rate"] = 0.0
    out["refund_severity_score"] = REFUND_SEVERITY.get(t["refund_status"], 0)

    # ---- aggregates ------------------------------------------------------------------------
    out["month"] = int(t["timestamp"].month)
    out["price_discount_ratio"] = float(t["discount"]) / (abs(price) + 1) if not np.isnan(price) else nan
    out["amount_per_quantity"] = amount / (float(t["quantity"]) + 1)
    vendor = t["vendor_id"]
    vendor_rows = df[_same(df, "vendor_id", vendor)] if not _is_missing(vendor) else None
    out["vendor_avg_quantity"] = float(vendor_rows["quantity"].mean()) if vendor_rows is not None else 0.0
    out["user_avg_session_duration"] = float(user_rows["session_duration"].mean()) if has_user else 0.0
    product = t["product_id"]
    out["product_popularity"] = (float(df.loc[_same(df, "product_id", product), "transaction_id"].count()) / max(1, n)
                                 if not _is_missing(product) else nan)
    out["vendor_unique_products"] = float(vendor_rows["product_id"].nunique()) if vendor_rows is not None else 0.0
    country = t["country"]
    out["country_avg_amount"] = (float(df.loc[_same(df, "country", country), "amount"].mean())
                                 if not _is_missing(country) else 0.0)
    if has_user:
        earlier = user_rows["timestamp"].drop(index=df.index[pos])
        out["time_since_prev_txn_sec"] = (t["timestamp"] - earlier.max()).total_seconds() if len(earlier) else 0.0
    else:
        out["time_since_prev_txn_sec"] = 0.0
    return out
