import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "apps" / "api"
sys.path.insert(0, str(ROOT / "tools"))


def load(name):
    return json.loads((ROOT / "contracts" / "examples" / f"{name}.json").read_text(encoding="utf-8"))


def demo_raw():
    return json.loads((APP / "fixtures" / "demo" / "snapshot.json").read_text(encoding="utf-8"))


def make_raw(transactions, *, cutoff="2026-03-06", coverage=("2026-01-01", None), accounts=None,
             subscriptions=(), connections=None, status="ready"):
    """最小合成快照：一个连接、一张信用卡 + 一个支票账户。"""
    cov_through = coverage[1] or cutoff
    accounts = accounts or [
        {"id": "chk", "label": "支票", "kind": "cash", "sourceBalanceCents": 50000},
        {"id": "card", "label": "卡", "kind": "credit_card", "sourceBalanceCents": 0},
    ]
    txs = []
    for i, t in enumerate(transactions):
        t = dict(t)
        t.setdefault("id", f"t{i}")
        t.setdefault("accountId", "card")
        t.setdefault("status", "posted")
        txs.append(t)
    return {
        "version": "test-v1", "sourceMode": "verified_snapshot", "cutoff": cutoff,
        "connections": connections or [{
            "id": "c1", "institution": "合成银行", "status": status,
            "coverage": {"from": coverage[0], "through": cov_through},
            "transactionSourceUpdatedAt": None, "appLastSuccessfulReadAt": None,
            "canRequestUpdate": False, "accounts": accounts}],
        "transactions": txs, "subscriptions": list(subscriptions),
    }


@pytest.fixture
def raw_factory():
    return make_raw
