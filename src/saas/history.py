"""Each merchant's order history: what was scored, what was decided, and what really happened.

One SQLite file per merchant workspace (``<data dir>/<workspace id>/orders.db``), kept apart from
every other merchant's. It does two jobs:

1. Memory for scoring. A new order is scored together with earlier orders that share its customer,
   device, IP address, phone or delivery address, plus a sample of the merchant's recent orders for
   population-level features (amount percentiles, category averages). Only orders placed before
   the new one are used, so a score never sees the future.
2. The record a merchant works from: decisions, the review queue, reviewers' calls and outcomes
   (fraud or legitimate) that later feed retraining.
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
              "outcome", "outcome_at", "received_at")


class OrderStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as conn:
            # Write-ahead logging: readers (scoring, the web app) don't wait for a writer.
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)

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

    def add(self, payload: Dict[str, Any], result: Optional[Dict[str, Any]] = None, history_used: int = 0) -> None:
        result = result or {}
        review = "open" if result.get("decision") == "review" else "none"
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO orders (transaction_id, txn_time, received_at, user_id, device_id, ip_address, phone_hash, "
                "address_hash, amount, payload, score, probability, decision, reasons, model_version, history_used, "
                "review_status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    payload["transaction_id"], payload["timestamp"], time.time(), payload["user_id"],
                    payload.get("device_id"), payload.get("ip_address"), payload.get("phone_number"),
                    payload.get("delivery_address"), float(payload["amount"]), json.dumps(payload, sort_keys=True),
                    result.get("score"), result.get("probability"), result.get("decision"),
                    json.dumps(result.get("reasons", [])), result.get("model_version"), int(history_used), review,
                ),
            )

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
             before_id: Optional[int] = None, limit: int = 50) -> Dict[str, Any]:
        where, params = [], []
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
        return {
            "days": days,
            "by_decision": by_decision,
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
