"""What the shop should do next with an order, in plain words, not just a score.

Most Nigerian shoppers pay on delivery, and a shop that refuses it loses them to the next seller.
So instead of approve-or-block, a risky pay-on-delivery order climbs a ladder, and each step costs
the customer a little more commitment:

    approve -> confirm on WhatsApp -> ask for the delivery fee first -> ask for a deposit
            -> payment before dispatch -> block

The model's score picks the step (the shop sets where each step starts). Two plain rules sit
beside the model, because shops trust what they can explain:

- a known good customer (two or more delivered and paid orders on the same phone, none refused or
  fraud) is approved unless the score is in the block band;
- a phone with three or more failed deliveries (refused, no answer, rescheduled) goes straight to
  payment before dispatch, the "three strikes" sellers already use.

Bank-transfer and USSD orders get one more step whatever the score: someone checks the money is
in the account before the goods leave, because fake transfer alerts and receipts are common. A
screenshot never counts.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

STEPS = ("approve", "confirm", "delivery_fee", "deposit", "prepay", "block")
LABELS = {
    "approve": "Approve",
    "confirm": "Confirm on WhatsApp before dispatch",
    "delivery_fee": "Ask for the delivery fee first",
    "deposit": "Ask for a deposit first",
    "prepay": "Payment before dispatch",
    "block": "Block",
}
FAILED_DELIVERIES = ("refused", "no_answer", "rescheduled", "returned")
DELIVERY_STATUSES = ("delivered",) + FAILED_DELIVERIES
STRIKES = 3
KNOWN_GOOD = 2

# Where each pay-on-delivery step starts on the 0-1000 score, between the review and block lines.
DEFAULT_LADDER = {"delivery_fee": 450, "deposit": 580}


def payment_kind(method: Optional[str]) -> str:
    text = (method or "").lower()
    if any(w in text for w in ("delivery", "cod", "cash", "pod")):
        return "on_delivery"
    if any(w in text for w in ("transfer", "ussd", "bank")):
        return "transfer"
    if text in ("", "unknown"):
        return "unknown"
    return "online"  # card or wallet: the payment provider has already confirmed it


def check_ladder(thresholds: Dict[str, int], ladder: Dict[str, int]) -> Dict[str, int]:
    fee, dep = int(ladder["delivery_fee"]), int(ladder["deposit"])
    if not thresholds["review"] <= fee <= dep <= thresholds["block"]:
        raise ValueError("The steps must go up in order: review line, delivery fee, deposit, block line.")
    return {"delivery_fee": fee, "deposit": dep}


def next_step(score: int, thresholds: Dict[str, int], ladder: Dict[str, int], payload: Dict[str, Any],
              record: Dict[str, int], shop_name: str = "") -> Dict[str, Any]:
    """The step, a one-line reason, a ready WhatsApp message where one helps, and the money check."""
    kind = payment_kind(payload.get("payment_method"))
    failed = sum(record.get(s, 0) for s in FAILED_DELIVERIES)
    good = record.get("delivered", 0) >= KNOWN_GOOD and failed == 0 and record.get("fraud", 0) == 0

    if score >= thresholds["block"]:
        step, why = "block", "The score is in your block band."
    elif failed >= STRIKES and kind in ("on_delivery", "unknown"):
        step, why = "prepay", f"{failed} earlier deliveries to this phone failed (refused, no answer or rescheduled)."
    elif good:
        step, why = "approve", f"Known good customer: {record['delivered']} earlier orders delivered and paid."
    elif score < thresholds["review"]:
        step, why = "approve", "The score is below your review line."
    elif kind == "online":
        step, why = "confirm", "Paid online but the score is in your review band: check it before dispatch."
    elif score >= ladder["deposit"]:
        step, why = "deposit", "High score for a pay-on-delivery order."
    elif score >= ladder["delivery_fee"]:
        step, why = "delivery_fee", "Raised score for a pay-on-delivery order."
    else:
        step, why = "confirm", "The score is in your review band."

    out: Dict[str, Any] = {
        "next_step": step,
        "next_step_label": LABELS[step],
        "next_step_why": why,
        "money_check": kind == "transfer" and step != "block",
        "known_good": good,
        "failed_deliveries": failed,
        "confirm_message": None,
    }
    if step in ("confirm", "delivery_fee", "deposit", "prepay"):
        out["confirm_message"] = confirm_message(step, payload, shop_name)
    return out


def confirm_message(step: str, payload: Dict[str, Any], shop_name: str = "") -> str:
    shop = shop_name or "our shop"
    amount = f"₦{float(payload.get('amount') or 0):,.0f}"
    ref = payload.get("transaction_id", "")
    ask = {
        "confirm": "Please reply YES to confirm, and tell us a good time for delivery today or tomorrow.",
        "delivery_fee": "To book the rider, please pay the delivery fee first, then we dispatch and you pay the "
                        "rest when it arrives.",
        "deposit": "To hold it for you, please pay a deposit first, then the rest when it arrives.",
        "prepay": "For this order we need payment before dispatch. We'll send it as soon as the money is in.",
    }[step]
    return f"Hello, this is {shop} about your order {ref} ({amount}). {ask} Thank you."
