"""Going live: backups hold everything, and a real server won't start with development settings."""

from __future__ import annotations

import sqlite3
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_saas_service import _key, _order, _signup, client  # noqa: F401  (client is a fixture)


def test_backup_holds_accounts_and_every_business_orders(client: TestClient, tmp_path: Path) -> None:  # noqa: F811
    from src.saas import backup

    token, ws = _signup(client, "ada@b.co")
    key = _key(client, token, ws)
    for i in range(3):
        assert client.post("/v1/orders/score", json=_order(i), headers={"X-API-Key": key}).status_code == 200

    out = backup.make_backup(tmp_path / "backups", keep=5)
    assert out.name.startswith("moniguard-") and out.name.endswith(".tar.gz")
    assert oct(out.stat().st_mode & 0o777) == "0o600"
    extract = tmp_path / "restore"
    with tarfile.open(out) as tar:
        tar.extractall(extract, filter="data")
    [folder] = list(extract.iterdir())
    with sqlite3.connect(folder / "control.db") as conn:
        assert conn.execute("SELECT email FROM users").fetchall() == [("ada@b.co",)]
    with sqlite3.connect(folder / "workspaces" / ws / "orders.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 3


def test_old_backups_are_pruned(tmp_path: Path) -> None:
    from src.saas import backup

    for day in range(1, 6):
        (tmp_path / f"moniguard-202612{day:02d}-000000.tar.gz").write_bytes(b"x")
    (tmp_path / "keep-me.txt").write_text("not a backup")
    removed = backup._prune(tmp_path, keep=2)
    assert [p.name for p in removed] == [f"moniguard-202612{d:02d}-000000.tar.gz" for d in (1, 2, 3)]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "keep-me.txt", "moniguard-20261204-000000.tar.gz", "moniguard-20261205-000000.tar.gz",
    ]


@pytest.mark.parametrize("key, url, ok", [
    ("", "https://mg.example.com", False),
    ("moniguard-dev-only-hash-key", "https://mg.example.com", False),
    ("short", "https://mg.example.com", False),
    ("x" * 48, "http://mg.example.com", False),
    ("x" * 48, "https://mg.example.com", True),
])
def test_a_real_server_needs_its_secrets(monkeypatch: pytest.MonkeyPatch, key: str, url: str, ok: bool) -> None:
    from src.saas.workspaces import check_secrets

    monkeypatch.setenv("MONIGUARD_REQUIRE_SECRETS", "1")
    monkeypatch.setenv("MONIGUARD_HASH_KEY", key)
    monkeypatch.setenv("MONIGUARD_PUBLIC_URL", url)
    if ok:
        check_secrets()
    else:
        with pytest.raises(RuntimeError, match="won't start"):
            check_secrets()
    monkeypatch.setenv("MONIGUARD_REQUIRE_SECRETS", "0")
    check_secrets()  # a laptop or a test run needs none of this
