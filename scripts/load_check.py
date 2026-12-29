"""How fast is scoring for a merchant with real history?

Starts the service the way it runs in production (uvicorn, one process), signs up a merchant,
loads 5,000 earlier orders into that merchant's history, then sends new orders from several
clients at once over HTTP and times each answer end to end.

Run: python scripts/load_check.py --orders 400 --clients 4
Writes reports/load_check.json. Exits 1 if the 95th-percentile time is over --p95-budget-ms.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "producer"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from eval_serving_history import _insert_many, _payload  # noqa: E402
from offline_train_demo import generate_historical_dataset  # noqa: E402
from src.saas.history import OrderStore  # noqa: E402
from src.saas.orders import Order, to_payload  # noqa: E402

PASSWORD = "speed check passphrase 1"
ORDER_FIELDS = set(Order.model_fields)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _call(base: str, method: str, path: str, body=None, headers=None):
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"null")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", type=int, default=5000)
    ap.add_argument("--orders", type=int, default=400)
    ap.add_argument("--clients", type=int, default=4)
    ap.add_argument("--p95-budget-ms", type=float, default=1500)
    ap.add_argument("--output", default=str(REPO_ROOT / "reports" / "load_check.json"))
    args = ap.parse_args()

    df = generate_historical_dataset(args.history + args.orders, 60, seed=7)
    rows = df.to_dict("records")
    old, new = rows[: args.history], rows[args.history:]

    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "MONIGUARD_CONTROL_DB": f"{tmp}/control.db", "MONIGUARD_DATA_DIR": f"{tmp}/ws",
               "MONIGUARD_SCORE_PER_MINUTE_PER_WORKSPACE": "1000000", "MONIGUARD_SCORE_PER_MINUTE_PER_IP": "1000000",
               "MONIGUARD_HASH_KEY": "load-check"}
        port = _free_port()
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.saas.service:app", "--host", "127.0.0.1",
                                 "--port", str(port), "--log-level", "warning"], cwd=REPO_ROOT, env=env)
        base = f"http://127.0.0.1:{port}"
        try:
            for _ in range(120):
                try:
                    urllib.request.urlopen(base + "/health", timeout=1)
                    break
                except OSError:
                    time.sleep(0.5)
            out = _call(base, "POST", "/v1/auth/signup", {"email": "load@example.com", "password": PASSWORD,
                                                         "workspace_name": "Load check"})
            token, ws = out["token"], out["workspace"]["id"]
            key = _call(base, "POST", f"/v1/workspaces/{ws}/api-keys", {"name": "load"},
                        {"Authorization": f"Bearer {token}"})["key"]

            # Earlier orders go straight into the merchant's history, hashed the way the service hashes them.
            os.environ.update(env)
            from src.saas.workspaces import hash_key, workspace_dir

            store = OrderStore(workspace_dir(ws) / "orders.db")
            secret = hash_key(ws)
            _insert_many(store, [to_payload(Order(**{k: v for k, v in _payload(r).items() if k in ORDER_FIELDS and v is not None}), secret)
                                 for r in old])

            bodies = [{k: v for k, v in _payload(r).items() if k in ORDER_FIELDS and v is not None} for r in new]
            times, errors, lock = [], [], threading.Lock()

            def worker(chunk):
                for b in chunk:
                    started = time.perf_counter()
                    try:
                        _call(base, "POST", "/v1/orders/score", b, {"X-API-Key": key})
                        with lock:
                            times.append((time.perf_counter() - started) * 1000)
                    except (urllib.error.URLError, OSError) as exc:
                        with lock:
                            errors.append(str(exc))

            _call(base, "POST", "/v1/orders/score", bodies.pop(), {"X-API-Key": key})  # load the model once
            threads = [threading.Thread(target=worker, args=(bodies[i:: args.clients],)) for i in range(args.clients)]
            wall = time.perf_counter()
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            wall = time.perf_counter() - wall
        finally:
            proc.terminate()
            proc.wait(timeout=10)

    t = np.array(times)
    report = {
        "history_orders": args.history,
        "orders_sent": len(bodies),
        "clients": args.clients,
        "errors": len(errors),
        "p50_ms": round(float(np.percentile(t, 50)), 1),
        "p95_ms": round(float(np.percentile(t, 95)), 1),
        "p99_ms": round(float(np.percentile(t, 99)), 1),
        "orders_per_second": round(len(t) / wall, 1),
        "p95_budget_ms": args.p95_budget_ms,
    }
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    if errors:
        print("errors:", errors[:5])
    return 0 if not errors and report["p95_ms"] <= args.p95_budget_ms else 1


if __name__ == "__main__":
    sys.exit(main())
