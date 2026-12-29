"""Where each merchant's data lives, and the shared scorer.

Settings:
  MONIGUARD_CONTROL_DB     accounts and workspaces (default data/saas/control.db)
  MONIGUARD_DATA_DIR       one folder per merchant workspace (default data/saas/workspaces)
  MONIGUARD_MODELS_DIR     model artifacts (default moniguard/models/offline_demo)
  MONIGUARD_HASH_KEY       secret used to hash phone numbers and addresses; set it on a real server
"""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from typing import Dict, Optional, Tuple

from src.saas.accounts import ControlPlane, is_valid_workspace_id
from src.saas.history import OrderStore

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DIR = REPO_ROOT / "data" / "saas"

_lock = threading.Lock()
_control: Optional[ControlPlane] = None
_control_path: Optional[Path] = None
_stores: Dict[Tuple[str, str], OrderStore] = {}
_scorers: Dict[str, object] = {}


def control_db_path() -> Path:
    return Path(os.getenv("MONIGUARD_CONTROL_DB", str(DEFAULT_DIR / "control.db")))


def data_root() -> Path:
    return Path(os.getenv("MONIGUARD_DATA_DIR", str(DEFAULT_DIR / "workspaces")))


def models_dir() -> Path:
    return Path(os.getenv("MONIGUARD_MODELS_DIR", str(REPO_ROOT / "moniguard" / "models" / "offline_demo")))


def provision(workspace_id: str) -> None:
    workspace_dir(workspace_id).mkdir(parents=True, exist_ok=False)


def workspace_dir(workspace_id: str) -> Path:
    # The id format is checked before it ever becomes part of a path.
    if not is_valid_workspace_id(workspace_id):
        raise ValueError("invalid workspace id")
    return data_root() / workspace_id


def get_control_plane() -> ControlPlane:
    global _control, _control_path
    path = control_db_path()
    with _lock:
        if _control is None or _control_path != path:
            _control = ControlPlane(path, provision_workspace=provision)
            _control_path = path
        return _control


def get_store(workspace_id: str) -> OrderStore:
    key = (str(data_root()), workspace_id)
    with _lock:
        if key not in _stores:
            _stores[key] = OrderStore(workspace_dir(workspace_id) / "orders.db")
        return _stores[key]


def forget_store(workspace_id: str) -> None:
    """Drop the cached store, before its files are deleted."""
    with _lock:
        _stores.pop((str(data_root()), workspace_id), None)


def get_scorer():  # -> FraudScorer
    from src.inference.scoring import FraudScorer

    path = str(models_dir())
    with _lock:
        if path not in _scorers:
            _scorers[path] = FraudScorer(models_dir=Path(path))
        return _scorers[path]


def hash_key(workspace_id: str) -> bytes:
    """Per-merchant key for hashing phones and addresses: the same phone hashes differently at
    two merchants, so their stores can't be joined."""
    secret = os.getenv("MONIGUARD_HASH_KEY") or DEV_HASH_KEY
    return hashlib.sha256(f"{secret}:{workspace_id}".encode()).digest()


DEV_HASH_KEY = "moniguard-dev-only-hash-key"


def check_secrets() -> None:
    """With MONIGUARD_REQUIRE_SECRETS=1 (set in the Docker image), refuse to start without the
    settings a real server must have, rather than run with a development default."""
    if os.getenv("MONIGUARD_REQUIRE_SECRETS", "0").strip() != "1":
        return
    problems = []
    key = os.getenv("MONIGUARD_HASH_KEY", "")
    if len(key) < 32 or key == DEV_HASH_KEY:
        problems.append("MONIGUARD_HASH_KEY must be a random value of at least 32 characters "
                        "(for example: python -c \"import secrets; print(secrets.token_urlsafe(48))\")")
    if not os.getenv("MONIGUARD_PUBLIC_URL", "").startswith("https://"):
        problems.append("MONIGUARD_PUBLIC_URL must be the https:// address people open")
    if problems:
        raise RuntimeError("Moniguard won't start: " + "; ".join(problems) + ". See docs/GOING_LIVE.md.")
