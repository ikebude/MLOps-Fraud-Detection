"""The fast one-order feature path must give exactly the model inputs the training code gives."""

from __future__ import annotations

import random
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from eval_serving_history import _payload  # noqa: E402
from offline_train_demo import generate_historical_dataset  # noqa: E402


@pytest.fixture(scope="module")
def orders() -> list:
    from src.saas.orders import to_utc_iso

    df = generate_historical_dataset(1500, 20, seed=11)
    out = []
    for r in df.to_dict("records"):
        p = _payload(r)
        if p.get("registration_date"):
            p["registration_date"] = to_utc_iso(str(p["registration_date"]))  # as the service stores it
        out.append(p)
    return out


def _cases(orders: list, n: int = 60):
    """Targets with frames like the live store returns: same customer, device, IP, phone or address
    first, then a sample of other earlier orders. Some targets lose fields merchants often leave out."""
    rng = random.Random(5)
    by_user: dict = {}
    for i, o in enumerate(orders):
        by_user.setdefault(o["user_id"], []).append(i)
    repeat = [idxs[-1] for idxs in by_user.values() if len(idxs) > 1]
    picks = rng.sample(repeat, min(n // 2, len(repeat))) + rng.sample(range(50, len(orders)), n // 2)
    for k, i in enumerate(picks):
        target = dict(orders[i])
        earlier = [o for o in orders[:i] if o["timestamp"] < target["timestamp"]]
        related = [o for o in earlier if any(o.get(f) == target.get(f) for f in
                                             ("user_id", "device_id", "ip_address", "phone_number", "delivery_address"))]
        background = rng.sample(earlier, min(len(earlier), rng.choice([0, 5, 40, 300])))
        history = {o["transaction_id"]: o for o in related + background}
        if k % 5 == 1:
            for f in ("device_id", "ip_address", "phone_number", "delivery_address", "vendor_id", "product_id"):
                target[f] = None
        if k % 5 == 2:
            target["browser"] = None  # (registration_date is always filled in by the service)
        if k % 7 == 3:
            history = {}
        yield target, list(history.values())


def test_fast_path_matches_the_training_features(scorer, orders) -> None:
    checked = 0
    for target, history in _cases(orders):
        fast = scorer._build_feature_row(target, history, fast=True)
        slow = scorer._build_feature_row(target, history, fast=False)
        assert list(fast.columns) == list(slow.columns)
        a = fast.to_numpy(dtype=float)[0]
        b = slow.to_numpy(dtype=float)[0]
        bad = [(c, x, y) for c, x, y in zip(fast.columns, a, b) if not np.isclose(x, y, rtol=1e-9, atol=1e-9)]
        assert not bad, f"{target['transaction_id']} with {len(history)} earlier orders: {bad}"
        checked += 1
    assert checked >= 50


def test_fast_path_gives_the_same_scores(scorer, orders) -> None:
    for target, history in list(_cases(orders, 20)):
        fast = scorer.score(target, history=history)
        X = scorer._build_feature_row(target, history, fast=False)
        slow_proba = float(scorer.xgb_model.predict_proba(X)[:, 1][0])
        X_fast = scorer._build_feature_row(target, history, fast=True)
        assert float(scorer.xgb_model.predict_proba(X_fast)[:, 1][0]) == pytest.approx(slow_proba, abs=1e-12)
        assert 0 <= fast["score"] <= 1000
