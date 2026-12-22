"""Where does the time go when one order is scored with 5,000 earlier orders on file?

Run: python scripts/profile_scoring.py
Prints the 30 most expensive calls (cumulative time) over 40 scorings, in one process.
"""

from __future__ import annotations

import cProfile
import pstats
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "producer"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from eval_serving_history import _insert_many, _payload  # noqa: E402
from offline_train_demo import generate_historical_dataset  # noqa: E402
from src.inference.scoring import FraudScorer  # noqa: E402
from src.saas.history import OrderStore  # noqa: E402

rows = generate_historical_dataset(5040, 60, seed=7).to_dict("records")
scorer = FraudScorer(models_dir=REPO_ROOT / "moniguard" / "models" / "offline_demo")
with tempfile.TemporaryDirectory() as tmp:
    store = OrderStore(Path(tmp) / "orders.db")
    _insert_many(store, [_payload(r) for r in rows[:5000]])
    todo = [_payload(r) for r in rows[5000:]]
    scorer.score(todo[0], history=store.history_for(todo[0]))
    split = {"history_for": 0.0, "score": 0.0}
    prof = cProfile.Profile()
    prof.enable()
    for p in todo:
        t = time.perf_counter()
        h = store.history_for(p)
        split["history_for"] += time.perf_counter() - t
        t = time.perf_counter()
        scorer.score(p, history=h)
        split["score"] += time.perf_counter() - t
    prof.disable()
print({k: f"{v / len(todo) * 1000:.1f} ms per order" for k, v in split.items()})
pstats.Stats(prof).sort_stats("cumulative").print_stats(30)
