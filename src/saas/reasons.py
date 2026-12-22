"""Plain words for the model's reason codes, so a reviewer can act on them.

The scorer returns feature names such as ``shared_phone_number_count``. A person deciding whether
to ship an order needs "Phone number used by other customers" instead. Unknown names fall back to
the feature name with underscores turned into spaces, so a new feature never breaks a response.
"""

from __future__ import annotations

from typing import Any, Dict, List

LABELS: Dict[str, str] = {
    "age": "Customer's age",
    "session_duration": "Time spent on the site before ordering",
    "price": "Item price",
    "discount": "Discount on the order",
    "quantity": "Number of items",
    "amount": "Order amount",
    "return_request": "A return was requested",
    "account_age_days": "How new the account is",
    "amount_zscore": "Amount far from the usual order",
    "amount_percentile": "Amount compared with other orders",
    "is_high_value": "High-value order",
    "amount_to_user_avg_ratio": "Amount compared with this customer's usual",
    "amount_to_category_avg_ratio": "Amount compared with the category's usual",
    "session_amount_ratio": "Large amount for a short visit",
    "is_short_session": "Very short visit before ordering",
    "high_value_short_session": "High value after a very short visit",
    "fraud_risk_composite": "Several risk signs at once",
    "user_transaction_count": "Number of orders from this customer",
    "user_total_amount": "Total spent by this customer",
    "user_avg_transaction": "This customer's usual order size",
    "is_bulk_purchase": "Bulk order",
    "hour_of_day": "Time of day",
    "identity_mismatch_score": "Customer details don't match",
    "identity_verification_score": "Identity checks",
    "identity_confidence_score": "Confidence in who the customer is",
    "device_fingerprint_score": "Device fingerprint",
    "android_emulator_detection": "Order placed from an emulator",
    "browser_integrity_score": "Browser looks tampered with",
    "device_trust_score": "Device trust",
    "device_change_rate": "Customer keeps changing devices",
    "ip_risk_score": "Risky internet address",
    "proxy_detection_flag": "Order placed through a proxy",
    "vpn_usage_flag": "Order placed through a VPN",
    "failed_payment_ratio": "Earlier payments failed",
    "current_order_value_ratio": "Order much bigger than earlier ones",
    "payment_method_anomaly": "Unusual payment method for this customer",
    "payment_anomaly_score": "Unusual payment pattern",
    "payment_status_risk": "Payment status",
    "fraud_ring_score": "Linked to other risky accounts",
    "user_reputation_score": "Customer's track record",
    "shared_ip_count": "Internet address used by other customers",
    "shared_phone_number_count": "Phone number used by other customers",
    "activity_timing_score": "Unusual timing of activity",
    "anomaly_frequency_score": "Repeated unusual activity",
    "behavioral_consistency_score": "Behaviour unlike this customer's usual",
    "session_behavior_score": "Unusual browsing before ordering",
    "product_price_anomaly_score": "Unusual price for the product",
    "address_reuse_rate": "Delivery address reused",
    "shared_address_count": "Delivery address used by other customers",
    "refund_abuse_score": "Pattern of refund claims",
    "failed_delivery_pattern": "Earlier deliveries refused or failed",
    "refund_to_purchase_ratio": "Many refunds compared with purchases",
    "delivery_dispute_rate": "Earlier delivery disputes",
    "refund_severity_score": "Size of earlier refunds",
    "month": "Month of the year",
    "price_discount_ratio": "Discount compared with price",
    "amount_per_quantity": "Amount per item",
    "vendor_avg_quantity": "Vendor's usual order size",
    "user_avg_session_duration": "This customer's usual visit length",
    "product_popularity": "How often the product is bought",
    "vendor_unique_products": "Size of the vendor's range",
    "country_avg_amount": "Usual order size in the country",
    "time_since_prev_txn_sec": "Time since this customer's last order",
}


def label(feature: str) -> str:
    return LABELS.get(feature, feature.replace("_", " ").capitalize())


def with_labels(reasons: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{**r, "label": label(str(r.get("feature", "")))} for r in reasons]
