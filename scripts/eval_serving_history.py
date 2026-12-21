"""How much does memory help the live scoring path?

The README's batch PR-AUC (0.959) computes per-customer, per-device and per-IP features over the
whole dataset. The old /v1/score saw one order at a time, so those features saw only that order
(PR-AUC 0.837 on 3,000 test orders). The service in src/saas keeps each merchant's past orders
and scores a new order together with its earlier related orders.

This script rebuilds the exact dataset behind reports/metrics.json, replays it in time order
through the service's OrderStore, and scores the same random sample of test-period orders two
ways: alone (the old path) and with history (the new path). Only orders placed before each scored
order are in the store when it is scored.

Run: python scripts/eval_serving_history.py --sample 1000
Writes reports/serving_history.json.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, roc_auc_score

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "producer"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from offline_train_demo import generate_historical_dataset, recall_at_alert_rate  # noqa: E402
from src.inference.scoring import FraudScorer  # noqa: E402
from src.saas.history import OrderStore  # noqa: E402
from src.saas.orders import to_utc_iso  # noqa: E402

LABELS = ("is_fraud", "fraud_type")


def _payload(row: dict) -> dict:
    out = {k: v for k, v in row.items() if k not in LABELS}
    out["timestamp"] = to_utc_iso(str(out["timestamp"]))
    for k, v in list(out.items()):
        if isinstance(v, (np.integer,)):
            out[k] = int(v)
        elif isinstance(v, (np.floating,)):
            out[k] = float(v)
        elif isinstance(v, (np.bool_,)):
            out[k] = bool(v)
        elif v is not None and isinstance(v, float) and np.isnan(v):
            out[k] = None
    return out


def _insert_many(store: OrderStore, payloads: list) -> None:
    with sqlite3.connect(store.db_path) as conn:
        conn.executemany(
            "INSERT INTO orders (transaction_id, txn_time, received_at, user_id, device_id, ip_address, phone_hash, "
            "address_hash, amount, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (p["transaction_id"], p["timestamp"], time.time(), p["user_id"], p.get("device_id"), p.get("ip_address"),
                 p.get("phone_number"), p.get("delivery_address"), float(p["amount"]), json.dumps(p, sort_keys=True,
                                                                                                    default=str))
                for p in payloads
            ],
        )


def _summary(y: np.ndarray, p: np.ndarray, ms: list) -> dict:
    return {
        "pr_auc": round(float(average_precision_score(y, p)), 4),
        "roc_auc": round(float(roc_auc_score(y, p)), 4),
        "recall_at_5pct_alert_rate": round(recall_at_alert_rate(y, p, 0.05), 4),
        "p95_latency_ms": round(float(np.percentile(ms, 95)), 1),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n-transactions", type=int, default=60000)
    ap.add_argument("--days", type=int, default=180)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--sample", type=int, default=1000)
    ap.add_argument("--models-dir", type=str, default=str(REPO_ROOT / "moniguard" / "models" / "offline_demo"))
    ap.add_argument("--output", type=str, default=str(REPO_ROOT / "reports" / "serving_history.json"))
    args = ap.parse_args()

    t0 = time.time()
    print(f"Rebuilding the dataset ({args.n_transactions} orders, {args.days} days, seed {args.seed})...")
    df = generate_historical_dataset(args.n_transactions, args.days, seed=args.seed)
    df = df.sort_values("timestamp").reset_index(drop=True)
    split_ts = pd.to_datetime(df.iloc[int(len(df) * 0.7)]["timestamp"])
    is_test = pd.to_datetime(df["timestamp"]) >= split_ts
    test_idx = np.flatnonzero(is_test.to_numpy())
    pick = set(np.random.RandomState(args.seed).choice(test_idx, size=min(args.sample, len(test_idx)), replace=False))

    scorer = FraudScorer(models_dir=Path(args.models_dir))
    rows = df.to_dict("records")
    with tempfile.TemporaryDirectory() as tmp:
        store = OrderStore(Path(tmp) / "orders.db")
        _insert_many(store, [_payload(r) for r, t in zip(rows, is_test) if not t])
        print(f"Stored {int((~is_test).sum())} training-period orders; replaying {len(test_idx)} test-period orders...")
        alone_p, hist_p, ys, alone_ms, hist_ms, sizes = [], [], [], [], [], []
        pending = []
        for i in test_idx:
            payload = _payload(rows[i])
            if i in pick:
                if pending:
                    _insert_many(store, pending)
                    pending = []
                ys.append(int(rows[i]["is_fraud"]))
                s = time.perf_counter()
                alone_p.append(scorer.score(payload)["probability"])
                alone_ms.append((time.perf_counter() - s) * 1000)
                s = time.perf_counter()
                history = store.history_for(payload)
                hist_p.append(scorer.score(payload, history=history)["probability"])
                hist_ms.append((time.perf_counter() - s) * 1000)
                sizes.append(len(history))
            pending.append(payload)
    y = np.array(ys)
    report = {
        "description": "test-period sample scored one order at a time, alone vs with the merchant's earlier orders "
                       "(src/saas/history.OrderStore); same model, same orders",
        "dataset": {"n_transactions": args.n_transactions, "days": args.days, "seed": args.seed},
        "n_scored": int(len(y)),
        "n_fraud": int(y.sum()),
        "alone": _summary(y, np.array(alone_p), alone_ms),
        "with_history": _summary(y, np.array(hist_p), hist_ms),
        "median_history_orders": int(np.median(sizes)),
        "elapsed_seconds": round(time.time() - t0, 1),
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
