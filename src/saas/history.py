"""Each merchant's order history: what was scored, what was decided, and what really happened.

One SQLite file per merchant workspace (``<data dir>/<workspace id>/orders.db``), kept apart from
every other merchant's. It does two jobs:

1. Memory for scoring. A new order is scored together with earlier orders that share its customer,
   device, IP address, phone or delivery address, plus a sample of the merchant's recent orders for
   population-level features (amount percentiles, category averages). Only orders placed before
   the new one are used, so a score never sees the future.
2. The record a merchant works from: decisions, the next step for each order, the review queue,
   reviewers' calls, delivery outcomes, transfer checks and outcomes (fraud or legitimate). The
   outcomes show how well the lines are set (stats, what-if); they are kept for retraining but
   nothing retrains on them by itself yet.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

LOOKBACK_DAYS = 180
RELATED_LIMIT = 500
BACKGROUND_LIMIT = 2000

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transaction_id TEXT NOT NULL UNIQUE,
    txn_time TEXT NOT NULL,
    received_at REAL NOT NULL,
    user_id TEXT NOT NULL,
    device_id TEXT,
    ip_address TEXT,
    phone_hash TEXT,
    address_hash TEXT,
    amount REAL NOT NULL,
    payload TEXT NOT NULL,
    score INTEGER,
    probability REAL,
    decision TEXT,
    reasons TEXT,
    model_version TEXT,
    history_used INTEGER NOT NULL DEFAULT 0,
    review_status TEXT NOT NULL DEFAULT 'none' CHECK (review_status IN ('none', 'open', 'approved', 'rejected')),
    reviewed_by INTEGER,
    reviewed_at REAL,
    review_note TEXT,
    outcome TEXT CHECK (outcome IN ('fraud', 'legit')),
    outcome_at REAL
);
CREATE INDEX IF NOT EXISTS idx_orders_time ON orders(txn_time);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id, txn_time);
CREATE INDEX IF NOT EXISTS idx_orders_device ON orders(device_id, txn_time);
CREATE INDEX IF NOT EXISTS idx_orders_ip ON orders(ip_address, txn_time);
CREATE INDEX IF NOT EXISTS idx_orders_phone ON orders(phone_hash, txn_time);
CREATE INDEX IF NOT EXISTS idx_orders_address ON orders(address_hash, txn_time);
CREATE INDEX IF NOT EXISTS idx_orders_review ON orders(review_status, txn_time);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_LINK_COLUMNS = (("user_id", "user_id"), ("device_id", "device_id"), ("ip_address", "ip_address"),
                 ("phone_hash", "phone_number"), ("address_hash", "delivery_address"))
ROW_FIELDS = ("transaction_id", "txn_time", "user_id", "amount", "score", "probability", "decision",
              "model_version", "history_used", "review_status", "reviewed_by", "reviewed_at", "review_note",
              "outcome", "outcome_at", "received_at", "next_step", "delivery_status", "delivery_at",
              "money_check", "payment_confirmed_by", "payment_confirmed_at", "imported")


class OrderStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as conn:
            # Write-ahead logging: readers (scoring, the web app) don't wait for a writer.
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            # Added Dec 2026: next steps, delivery outcomes and transfer checks.
            have = {r["name"] for r in conn.execute("PRAGMA table_info(orders)")}
            for col, kind in (("next_step", "TEXT"), ("delivery_status", "TEXT"), ("delivery_at", "REAL"),
                              ("payment_confirmed_by", "INTEGER"), ("payment_confirmed_at", "REAL"),
                              ("money_check", "INTEGER NOT NULL DEFAULT 0"), ("imported", "INTEGER NOT NULL DEFAULT 0")):
                if col not in have:
                    conn.execute(f"ALTER TABLE orders ADD COLUMN {col} {kind}")

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous = NORMAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---- memory for scoring ------------------------------------------------------------
    def history_for(self, payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Earlier orders linked to this one, plus recent orders for population features."""
        t = payload["timestamp"]
        since = (datetime.fromisoformat(t) - timedelta(days=LOOKBACK_DAYS)).isoformat()
        links, params = [], []
        for column, field in _LINK_COLUMNS:
            value = payload.get(field)
            if value:
                links.append(f"{column} = ?")
                params.append(value)
        rows: Dict[int, str] = {}
        with self._conn() as conn:
            if links:
                for r in conn.execute(
                    f"SELECT id, payload FROM orders WHERE txn_time < ? AND txn_time >= ? AND ({' OR '.join(links)}) "
                    f"ORDER BY txn_time DESC LIMIT {RELATED_LIMIT}",
                    [t, since, *params],
                ):
                    rows[r["id"]] = r["payload"]
            for r in conn.execute(
                f"SELECT id, payload FROM orders WHERE txn_time < ? ORDER BY txn_time DESC LIMIT {BACKGROUND_LIMIT}", (t,)
            ):
                rows.setdefault(r["id"], r["payload"])
        return [json.loads(p) for p in rows.values()]

    # ---- writing -----------------------------------------------------------------------
    def find(self, transaction_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM orders WHERE transaction_id = ?", (transaction_id,)).fetchone()
        return self._out(row) if row else None

    def add(self, payload: Dict[str, Any], result: Optional[Dict[str, Any]] = None, history_used: int = 0,
            imported: bool = False, outcome: Optional[str] = None, delivery_status: Optional[str] = None) -> None:
        result = result or {}
        review = "open" if result.get("decision") == "review" else "none"
        now = time.time()
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO orders (transaction_id, txn_time, received_at, user_id, device_id, ip_address, phone_hash, "
                "address_hash, amount, payload, score, probability, decision, reasons, model_version, history_used, "
                "review_status, next_step, money_check, imported, outcome, outcome_at, delivery_status, delivery_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    payload["transaction_id"], payload["timestamp"], now, payload["user_id"],
                    payload.get("device_id"), payload.get("ip_address"), payload.get("phone_number"),
                    payload.get("delivery_address"), float(payload["amount"]), json.dumps(payload, sort_keys=True),
                    result.get("score"), result.get("probability"), result.get("decision"),
                    json.dumps(result.get("reasons", [])), result.get("model_version"), int(history_used), review,
                    result.get("next_step"), int(bool(result.get("money_check"))), int(imported),
                    outcome, now if outcome else None, delivery_status, now if delivery_status else None,
                ),
            )

    def customer_record(self, payload: Dict[str, Any]) -> Dict[str, int]:
        """Earlier deliveries and outcomes for the same phone (or the same customer id when there's no phone)."""
        key, value = ("phone_hash", payload.get("phone_number")) if payload.get("phone_number") else ("user_id", payload["user_id"])
        out = {s: 0 for s in ("delivered", "refused", "no_answer", "rescheduled", "returned", "fraud")}
        with self._conn() as conn:
            for status, n in conn.execute(
                f"SELECT delivery_status, COUNT(*) FROM orders WHERE {key} = ? AND txn_time < ? "
                "AND delivery_status IS NOT NULL GROUP BY delivery_status", (value, payload["timestamp"])
            ):
                out[status] = n
            out["fraud"] = conn.execute(
                f"SELECT COUNT(*) FROM orders WHERE {key} = ? AND txn_time < ? AND outcome = 'fraud'",
                (value, payload["timestamp"]),
            ).fetchone()[0]
        return out

    def set_delivery(self, transaction_id: str, status: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._conn() as conn:
            cur = conn.execute("UPDATE orders SET delivery_status = ?, delivery_at = ? WHERE transaction_id = ?",
                               (status, time.time(), transaction_id))
            if cur.rowcount == 0:
                return None
        return self.find(transaction_id)

    def confirm_payment(self, transaction_id: str, user_id: int) -> Optional[Dict[str, Any]]:
        with self._lock, self._conn() as conn:
            cur = conn.execute(
                "UPDATE orders SET payment_confirmed_by = ?, payment_confirmed_at = ? "
                "WHERE transaction_id = ? AND money_check = 1 AND payment_confirmed_at IS NULL",
                (user_id, time.time(), transaction_id))
            if cur.rowcount == 0:
                return None
        return self.find(transaction_id)

    def review(self, transaction_id: str, approve: bool, user_id: int, note: Optional[str]) -> Optional[Dict[str, Any]]:
        with self._lock, self._conn() as conn:
            cur = conn.execute(
                "UPDATE orders SET review_status = ?, reviewed_by = ?, reviewed_at = ?, review_note = ? "
                "WHERE transaction_id = ? AND review_status = 'open'",
                ("approved" if approve else "rejected", user_id, time.time(), note, transaction_id),
            )
            if cur.rowcount == 0:
                return None
        return self.find(transaction_id)

    def set_outcome(self, transaction_id: str, outcome: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._conn() as conn:
            cur = conn.execute(
                "UPDATE orders SET outcome = ?, outcome_at = ? WHERE transaction_id = ?",
                (outcome, time.time(), transaction_id),
            )
            if cur.rowcount == 0:
                return None
        return self.find(transaction_id)

    # ---- reading -----------------------------------------------------------------------
    @staticmethod
    def _out(row: sqlite3.Row, with_detail: bool = True) -> Dict[str, Any]:
        out = {k: row[k] for k in ROW_FIELDS}
        out["history_used"] = bool(out["history_used"])
        if with_detail:
            out["reasons"] = json.loads(row["reasons"] or "[]")
            payload = json.loads(row["payload"])
            # Hashes are an internal detail; show whether the order had a phone and address at all.
            payload["phone_number"] = "on file" if payload.get("phone_number") else None
            payload["delivery_address"] = "on file" if payload.get("delivery_address") else None
            out["order"] = payload
        return out

    def list(self, decision: Optional[str] = None, review_status: Optional[str] = None, outcome: Optional[str] = None,
             before_id: Optional[int] = None, limit: int = 50, awaiting_money: bool = False) -> Dict[str, Any]:
        where, params = [], []
        if awaiting_money:
            where.append("money_check = 1 AND payment_confirmed_at IS NULL AND decision != 'block'")
        if decision:
            where.append("decision = ?")
            params.append(decision)
        if review_status:
            where.append("review_status = ?")
            params.append(review_status)
        if outcome == "none":
            where.append("outcome IS NULL")
        elif outcome:
            where.append("outcome = ?")
            params.append(outcome)
        if before_id:
            where.append("id < ?")
            params.append(int(before_id))
        sql = "SELECT * FROM orders" + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 200)))
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        items = []
        for r in rows:
            item = self._out(r, with_detail=False)
            item["id"] = r["id"]
            items.append(item)
        return {"orders": items, "next_before_id": items[-1]["id"] if len(items) == params[-1] else None}

    def stats(self, days: int = 30) -> Dict[str, Any]:
        since = time.time() - days * 86400
        with self._conn() as conn:
            by_decision = {
                r[0]: {"orders": r[1], "amount": round(r[2] or 0, 2)}
                for r in conn.execute(
                    "SELECT decision, COUNT(*), SUM(amount) FROM orders WHERE received_at >= ? GROUP BY decision", (since,)
                )
            }
            open_reviews = conn.execute("SELECT COUNT(*) FROM orders WHERE review_status = 'open'").fetchone()[0]
            oldest = conn.execute("SELECT MIN(received_at) FROM orders WHERE review_status = 'open'").fetchone()[0]
            awaiting_money = conn.execute(
                "SELECT COUNT(*) FROM orders WHERE money_check = 1 AND payment_confirmed_at IS NULL AND decision != 'block'"
            ).fetchone()[0]
            by_step = {r[0]: r[1] for r in conn.execute(
                "SELECT next_step, COUNT(*) FROM orders WHERE received_at >= ? AND next_step IS NOT NULL GROUP BY next_step",
                (since,))}
            deliveries = {r[0]: r[1] for r in conn.execute(
                "SELECT delivery_status, COUNT(*) FROM orders WHERE received_at >= ? AND delivery_status IS NOT NULL "
                "GROUP BY delivery_status", (since,))}
            # Share of orders sent to review or blocked: the last day against the 28 before it.
            day = time.time() - 86400
            def flagged_share(lo: float, hi: float) -> Optional[float]:
                total, flagged = conn.execute(
                    "SELECT COUNT(*), SUM(decision IN ('review', 'block')) FROM orders WHERE imported = 0 "
                    "AND received_at >= ? AND received_at < ?", (lo, hi)).fetchone()
                return (flagged or 0) / total if total else None
            today_share = flagged_share(day, time.time() + 1)
            usual_share = flagged_share(day - 28 * 86400, day)
            labelled = conn.execute(
                "SELECT decision, outcome, COUNT(*) FROM orders WHERE outcome IS NOT NULL AND received_at >= ? "
                "GROUP BY decision, outcome", (since,)
            ).fetchall()
        flagged = {"fraud": 0, "legit": 0}
        passed = {"fraud": 0, "legit": 0}
        for decision, outcome, n in labelled:
            (flagged if decision in ("review", "block") else passed)[outcome] += n
        caught = flagged["fraud"]
        missed = passed["fraud"]
        spike = (today_share is not None and usual_share is not None and usual_share > 0
                 and today_share >= 2 * usual_share and today_share >= 0.05)
        return {
            "days": days,
            "by_decision": by_decision,
            "by_next_step": by_step,
            "deliveries": deliveries,
            "awaiting_money_check": awaiting_money,
            "oldest_review_waiting_seconds": round(time.time() - oldest) if oldest else None,
            "flagged_share_last_day": round(today_share, 3) if today_share is not None else None,
            "flagged_share_usual": round(usual_share, 3) if usual_share is not None else None,
            "flagged_spike": spike,
            "open_reviews": open_reviews,
            "labelled": {
                "flagged_and_fraud": caught,
                "flagged_but_legit": flagged["legit"],
                "passed_but_fraud": missed,
                "passed_and_legit": passed["legit"],
                "share_of_fraud_caught": round(caught / (caught + missed), 3) if caught + missed else None,
                "share_of_flags_that_were_fraud": round(caught / (caught + flagged["legit"]), 3)
                if caught + flagged["legit"] else None,
            },
        }

    def what_if(self, review: int, block: int, days: int = 30) -> Dict[str, Any]:
        """How the last ``days`` of scored orders would have been decided with other lines.

        Shown before an owner saves new lines: how many more or fewer orders go to review (the
        team's workload) or get blocked, and, where outcomes were recorded, how many frauds each
        set would have caught and how many good customers it would have stopped.
        """
        since = time.time() - days * 86400
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT score, outcome, amount FROM orders WHERE score IS NOT NULL AND imported = 0 AND received_at >= ?",
                (since,)).fetchall()

        def tally(r_line: int, b_line: int) -> Dict[str, Any]:
            out = {"approve": 0, "review": 0, "block": 0, "fraud_flagged": 0, "fraud_passed": 0,
                   "legit_flagged": 0, "amount_blocked": 0.0}
            for score, outcome, amount in rows:
                d = "block" if score >= b_line else "review" if score >= r_line else "approve"
                out[d] += 1
                if d == "block":
                    out["amount_blocked"] += amount or 0
                if outcome == "fraud":
                    out["fraud_flagged" if d != "approve" else "fraud_passed"] += 1
                elif outcome == "legit" and d != "approve":
                    out["legit_flagged"] += 1
            out["amount_blocked"] = round(out["amount_blocked"], 2)
            return out

        current = self.get_setting("thresholds", {"review": 300, "block": 700})
        labelled = sum(1 for r in rows if r["outcome"])
        return {"days": days, "orders": len(rows), "orders_with_outcome": labelled,
                "current": {"lines": current, **tally(current["review"], current["block"])},
                "proposed": {"lines": {"review": review, "block": block}, **tally(review, block)},
                "note": ("Outcomes are known for only part of these orders, and frauds that were stopped never "
                         "show what they would have cost, so treat the fraud counts as a floor.") if rows else
                        "No scored orders in this period yet."}

    # ---- settings ----------------------------------------------------------------------
    def get_setting(self, key: str, default: Any) -> Any:
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )
