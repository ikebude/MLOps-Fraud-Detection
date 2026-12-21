"""A daily email to each business's team when orders are waiting for review.

Run once a day (the going-live guide sets it up with cron):

    python -m src.saas.reminders

Each person gets one email listing every business of theirs with orders waiting, and only when
something has waited for more than an hour. People who turned summary emails off get nothing.
"""

from __future__ import annotations

import sys
import time
from typing import Dict, List, Optional

from src.saas import mail
from src.saas.workspaces import get_control_plane, get_store

WAITING_SECONDS = 3600


def waiting_reviews(workspace_id: str, now: Optional[float] = None) -> int:
    store = get_store(workspace_id)
    cutoff = (now or time.time()) - WAITING_SECONDS
    with store._conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE review_status = 'open' AND received_at <= ?", (cutoff,)
        ).fetchone()
    return int(row[0])


def send_reminders(now: Optional[float] = None) -> int:
    """Queue the emails. Returns how many people were emailed."""
    control = get_control_plane()
    per_person: Dict[str, List[str]] = {}
    for ws in control.admin_list_workspaces():
        if ws["suspended"]:
            continue
        waiting = waiting_reviews(ws["id"], now)
        if not waiting:
            continue
        line = f"- {ws['name']}: {waiting} order{'s' if waiting != 1 else ''} waiting"
        for member in control.members(ws["id"]):
            if control.wants_digest(member["id"]):
                per_person.setdefault(member["email"], []).append(line)
    for email, lines in per_person.items():
        body = (
            "These orders scored above your review line and are waiting for a decision:\n\n"
            + "\n".join(lines)
            + f"\n\nOpen the review queue: {mail.public_url()}/app/#/review\n\n"
            "You get this once a day while orders are waiting. Turn it off on Your account.\nMoniguard"
        )
        mail.enqueue(control, email, "Orders waiting for review", body)
    return len(per_person)


if __name__ == "__main__":
    print(f"Emailed {send_reminders()} people.")
    sys.exit(0)
