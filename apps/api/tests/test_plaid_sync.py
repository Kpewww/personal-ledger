"""增量同步：增删改、pending→posted、分页中断重来、重复 webhook、并发刷新、游标回滚。

用脚本化假客户端模拟 /transactions/sync 的分页语义；这不是对 Plaid Sandbox 或任何银行的实测。
"""
import pytest
from sqlalchemy import select

from finance_api.db.models import SourceTransaction, SyncCursor
from finance_api.db.session import make_engine, make_sessionmaker, migrate
from finance_api.ledger.engine import build_dashboard
from finance_api.ledger.model import snapshot_from_dict
from finance_api.ledger.rules import Rules
from finance_api.sources.plaid_sync import (
    MutationDuringPagination, SyncFailed, active_transactions, apply_sync, to_cents, to_ledger_transaction, webhook_seen,
)


def ptx(tid, amount, date="2026-03-02", pending=False, pending_id=None, detailed="FOOD_AND_DRINK_GROCERIES", name="合成超市"):
    return {"transaction_id": tid, "account_id": "acc", "amount": amount, "date": date, "datetime": None,
            "pending": pending, "pending_transaction_id": pending_id, "iso_currency_code": "USD",
            "merchant_name": name, "name": name, "payment_channel": "in store",
            "personal_finance_category": {"primary": detailed.split("_")[0], "detailed": detailed}}


class FakeSync:
    """按 cursor 返回预设分页；mutate_on 中的 cursor 首次被请求时抛分页期间变化。"""

    def __init__(self, pages: dict, mutate_on=(), always_mutate=False):
        self.pages = pages
        self.mutate_on = set(mutate_on)
        self.always_mutate = always_mutate
        self.calls = []

    def transactions_sync(self, connection_id, cursor, count):
        self.calls.append(cursor)
        if self.always_mutate and cursor is not None:
            raise MutationDuringPagination()
        if cursor in self.mutate_on:
            self.mutate_on.discard(cursor)
            raise MutationDuringPagination()
        return self.pages[cursor]


def page(next_cursor, has_more=False, added=(), modified=(), removed=()):
    return {"added": list(added), "modified": list(modified), "removed": [{"transaction_id": r, "account_id": "acc"} for r in removed],
            "next_cursor": next_cursor, "has_more": has_more}


@pytest.fixture
def Session(tmp_path):
    url = f"sqlite:///{tmp_path / 'sync.sqlite'}"
    migrate(url)
    return make_sessionmaker(make_engine(url))


def stored(db):
    return {r.transaction_id: (r.payload["amount"], r.removed) for r in db.scalars(select(SourceTransaction))}


def test_initial_pages_then_modify_remove_and_pending_to_posted(Session):
    client = FakeSync({
        None: page("c1", True, added=[ptx("a", 10.00), ptx("p", 7.25, pending=True)]),
        "c1": page("c2", False, added=[ptx("b", 3.10)]),
        "c2": page("c3", False, added=[ptx("p-posted", 7.50, pending_id="p")], modified=[ptx("a", 12.00)], removed=["p", "b"]),
    })
    with Session() as db:
        r = apply_sync(db, client, "conn")
        db.commit()
        assert (r.added, r.applied, r.cursor) == (3, True, "c2")
        r = apply_sync(db, client, "conn")
        db.commit()
        assert (r.added, r.modified, r.removed, r.cursor) == (1, 1, 2, "c3")
        assert stored(db) == {"a": (12.00, False), "p": (7.25, True), "b": (3.10, True), "p-posted": (7.50, False)}
        ledger = [to_ledger_transaction(t) for t in active_transactions(db, "conn")]
        posted = next(t for t in ledger if t["id"] == "p-posted")
        assert posted["pendingTransactionId"] == "p" and posted["amountCents"] == 750 and posted["postedOn"] == "2026-03-02"


def test_mutation_during_pagination_restarts_from_first_cursor(Session):
    client = FakeSync({
        "c0": page("c1", True, added=[ptx("x", 1.00)]),
        "c1": page("c2", False, added=[ptx("y", 2.00)]),
    }, mutate_on={"c1"})
    with Session() as db:
        db.add(SyncCursor(connection_id="conn", cursor="c0", applied_batches=0))
        db.commit()
        r = apply_sync(db, client, "conn")
        db.commit()
    assert client.calls == ["c0", "c1", "c0", "c1"]   # 整轮从 c0 重来，而不是只重试 c1
    assert r.restarts == 1 and r.cursor == "c2" and r.added == 2


def test_persistent_mutation_fails_without_moving_cursor(Session):
    client = FakeSync({"c0": page("c1", True, added=[ptx("x", 1.00)])}, always_mutate=True)
    with Session() as db:
        db.add(SyncCursor(connection_id="conn", cursor="c0", applied_batches=0))
        db.commit()
        with pytest.raises(SyncFailed):
            apply_sync(db, client, "conn", max_restarts=2)
        db.rollback()
        assert db.get(SyncCursor, "conn").cursor == "c0" and stored(db) == {}


def test_concurrent_refresh_applies_once(Session):
    """取完分页、写入前，另一同步已推进 cursor：比较交换失败，本轮丢弃，不重复应用。"""
    from sqlalchemy import update
    pages = {None: page("c1", False, added=[ptx("a", 5.00)])}
    client = FakeSync(pages)
    inner = client.transactions_sync

    def racing(connection_id, cursor, count):
        result = inner(connection_id, cursor, count)
        with Session() as other:
            other.execute(update(SyncCursor).where(SyncCursor.connection_id == "conn").values(cursor="c-other", applied_batches=1))
            other.commit()
        return result

    client.transactions_sync = racing
    with Session() as db:
        db.add(SyncCursor(connection_id="conn", cursor=None, applied_batches=0))
        db.commit()
        r = apply_sync(db, client, "conn")
        db.commit()
        assert r.applied is False and r.cursor == "c-other"
        assert db.get(SyncCursor, "conn").applied_batches == 1 and stored(db) == {}


def test_cursor_rolls_back_when_publish_fails(Session):
    client = FakeSync({None: page("c1", False, added=[ptx("a", 5.00)])})
    with Session() as db:
        apply_sync(db, client, "conn")
        db.rollback()  # 例如核账失败：不发布、不推进游标
        assert db.get(SyncCursor, "conn") is None or db.get(SyncCursor, "conn").cursor is None
        assert stored(db) == {}
        r = apply_sync(db, client, "conn")  # 下次从旧游标重放，结果相同
        db.commit()
        assert r.cursor == "c1" and stored(db) == {"a": (5.00, False)}


def test_replaying_same_page_is_idempotent(Session):
    with Session() as db:
        apply_sync(db, FakeSync({None: page("c1", False, added=[ptx("a", 5.00)])}), "conn")
        db.commit()
        db.get(SyncCursor, "conn").cursor = None  # 模拟游标回滚后重放同一批
        db.commit()
        apply_sync(db, FakeSync({None: page("c1", False, added=[ptx("a", 5.00)])}), "conn")
        db.commit()
        assert stored(db) == {"a": (5.00, False)}


def test_duplicate_webhook_triggers_once(Session):
    body = b'{"webhook_type":"TRANSACTIONS","webhook_code":"SYNC_UPDATES_AVAILABLE","item_id":"synthetic"}'
    with Session() as db:
        assert webhook_seen(db, "conn", body) is False
        assert webhook_seen(db, "conn", body) is True
        db.commit()


def test_plaid_mapping_feeds_ledger_engine():
    txs = [to_ledger_transaction(t) for t in (
        ptx("g", 12.34, date="2026-03-01"),
        ptx("pay", 200.00, date="2026-03-02", detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", name="合成还款"),
        ptx("ref", -2.34, date="2026-03-03", detailed="GENERAL_MERCHANDISE", name="合成百货"),
    )]
    assert txs[0]["amountCents"] == 1234 and txs[1]["nature"] == "card_payment"
    assert txs[0]["purchaseChannel"] == "in_store"
    assert to_cents(0.1 + 0.2) == 30
    for t in txs:
        t["accountId"] = "card"
    raw = {"version": "sandbox-test", "sourceMode": "connected", "cutoff": "2026-03-03",
           "connections": [{"id": "c", "institution": "合成", "status": "ready",
                            "coverage": {"from": "2026-03-01", "through": "2026-03-03"},
                            "accounts": [{"id": "card", "label": "卡", "kind": "credit_card", "sourceBalanceCents": 1000}]}],
           "transactions": txs}
    d, view = build_dashboard(snapshot_from_dict(raw), Rules())
    assert d["month"]["categoryNetCents"] == 1234
    # 无配对依据的卡内流入不猜测为退款，列待核实
    assert {x.tx_id: x.kind for x in view.decisions}["ref"] == "review"
    assert [i["kind"] for i in d["issues"]] == ["refund_unmatched", "coverage"]  # 近 7 日早于覆盖起点 → 部分覆盖


def test_pending_keeps_when_it_happened():
    from finance_api.sources.plaid_sync import to_ledger_transaction
    from finance_api.ledger.engine import build_dashboard
    from finance_api.ledger.model import snapshot_from_dict
    from finance_api.ledger.rules import Rules
    from conftest import make_raw
    t = {"transaction_id": "p", "account_id": "card", "amount": 12.5, "date": "2026-03-05", "pending": True,
         "authorized_date": "2026-03-04", "authorized_datetime": "2026-03-04T21:15:00Z", "name": "SYN CAFE",
         "merchant_name": "Syn Cafe", "iso_currency_code": "USD", "payment_channel": "in store",
         "personal_finance_category": {"primary": "FOOD_AND_DRINK", "detailed": "FOOD_AND_DRINK_COFFEE"}}
    tx = to_ledger_transaction(t)
    assert (tx["occurredOn"], tx["occurredAt"]) == ("2026-03-04", "2026-03-04T21:15:00Z")
    no_time = to_ledger_transaction({**t, "authorized_date": None, "authorized_datetime": None, "datetime": None})
    assert no_time["occurredOn"] == "2026-03-05" and "occurredAt" not in no_time
    raw = make_raw([])
    raw["transactions"] = [{**tx, "id": "p"}]
    d, _ = build_dashboard(snapshot_from_dict(raw), Rules())
    pend = [i for i in d["issues"] if i["kind"] == "pending"][0]
    assert (pend["occurredOn"], pend["occurredAt"]) == ("2026-03-04", "2026-03-04T21:15:00Z")


def test_posted_charges_count_on_the_day_they_happened_and_pending_days():
    from finance_api.sources.plaid_sync import to_ledger_transaction
    from finance_api.ledger.engine import build_dashboard
    from finance_api.ledger.model import snapshot_from_dict
    from finance_api.ledger.rules import Rules
    from conftest import make_raw
    base = {"account_id": "card", "iso_currency_code": "USD", "payment_channel": "in store", "name": "SYN HOT POT",
            "merchant_name": "Syn Hot Pot", "personal_finance_category": {"primary": "FOOD_AND_DRINK", "detailed": "FOOD_AND_DRINK_RESTAURANT"}}
    posted = to_ledger_transaction({**base, "transaction_id": "a", "amount": 192.21, "pending": False,
                                    "date": "2026-03-03", "authorized_date": "2026-03-01"})
    assert (posted["postedOn"], posted["bookedOn"]) == ("2026-03-01", "2026-03-03")      # 周日吃、周二入账 → 算周日
    same = to_ledger_transaction({**base, "transaction_id": "b", "amount": 5, "pending": False, "date": "2026-03-02"})
    assert same["postedOn"] == "2026-03-02" and "bookedOn" not in same                   # 没给消费日期就用入账日
    pend = to_ledger_transaction({**base, "transaction_id": "c", "amount": 13.9, "pending": True, "date": "2026-03-05",
                                  "authorized_date": "2026-03-04"})
    pay = to_ledger_transaction({**base, "transaction_id": "d", "amount": 500, "pending": True, "date": "2026-03-04",
                                 "name": "PAYMENT THANK YOU", "merchant_name": None,
                                 "personal_finance_category": {"primary": "LOAN_PAYMENTS", "detailed": "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"}})
    raw = make_raw([])
    raw["transactions"] = [{**t, "id": t["id"] if "id" in t else k} for k, t in
                           (("a", posted), ("b", same), ("c", pend), ("d", pay))]
    d, view = build_dashboard(snapshot_from_dict(raw), Rules())
    by_day = {x["date"]: x for x in d["spending"]["dayItems"]}
    assert "2026-03-01" in by_day and "2026-03-03" not in by_day
    assert d["spending"]["pendingDays"] == [{"date": "2026-03-04", "totalCents": 1390,
                                             "items": [{"merchant": "Syn Hot Pot", "amountCents": 1390, "categoryId": "dining"}]}]   # 还款不算


def test_pending_zelle_to_a_fixed_payee_counts_but_other_transfers_do_not():
    from finance_api.ledger.engine import build_dashboard
    from finance_api.ledger.model import snapshot_from_dict
    from finance_api.ledger.rules import Rules
    from conftest import make_raw
    raw = make_raw([
        {"id": "z1", "status": "pending", "amountCents": 160000, "occurredOn": "2026-03-05", "channel": "zelle",
         "counterparty": "SYN LANDLORD", "description": "ZELLE PAYMENT TO SYN LANDLORD", "accountId": "chk"},
        {"id": "z2", "status": "pending", "amountCents": 5000, "occurredOn": "2026-03-05", "channel": "zelle",
         "counterparty": "SYN STRANGER", "accountId": "chk"},
        {"id": "t1", "status": "pending", "amountCents": 120000, "occurredOn": "2026-03-05", "channel": "transfer",
         "nature": "own_transfer", "description": "ONLINE TRANSFER TO CHK", "accountId": "chk"},
    ])
    d, _ = build_dashboard(snapshot_from_dict(raw), Rules(fixed_payees={"Syn Landlord": "rent"}))
    items = [i for day in d["spending"]["pendingDays"] for i in day["items"]]
    assert items == [{"merchant": "SYN LANDLORD", "amountCents": 160000, "categoryId": "rent"}]


def test_income_days_list_this_months_income_but_not_transfers_refunds_or_split_zelle():
    from finance_api.ledger.engine import build_dashboard
    from finance_api.ledger.model import snapshot_from_dict
    from finance_api.ledger.rules import Rules
    from conftest import make_raw
    raw = make_raw([
        {"id": "pay", "amountCents": -300000, "postedOn": "2026-03-02", "nature": "income", "accountId": "chk",
         "merchant": "SYN EMPLOYER PAYROLL", "description": "SYN EMPLOYER PAYROLL"},
        {"id": "int", "amountCents": -125, "postedOn": "2026-03-05", "nature": "income", "accountId": "chk",
         "description": "INTEREST PAYMENT"},
        {"id": "old", "amountCents": -300000, "postedOn": "2026-02-27", "nature": "income", "accountId": "chk",
         "description": "SYN EMPLOYER PAYROLL"},                                                     # 上个月
        {"id": "own", "amountCents": -1000000, "postedOn": "2026-03-03", "nature": "own_transfer", "accountId": "chk",
         "description": "ONLINE TRANSFER FROM SAV"},                                                 # 本人互转
        {"id": "zl", "amountCents": -2000, "postedOn": "2026-03-04", "channel": "zelle", "counterparty": "SYN FRIEND",
         "accountId": "chk"},                                                                        # 朋友分摊
        {"id": "rf", "amountCents": -900, "postedOn": "2026-03-04", "channel": "card", "category": "shopping",
         "merchant": "SYN SHOP"},                                                                    # 未配对退款
        {"id": "pp", "status": "pending", "amountCents": -50000, "occurredOn": "2026-03-06", "nature": "income",
         "accountId": "chk", "description": "SYN PENDING DEPOSIT"},                                  # 待入账不算
    ])
    d, _ = build_dashboard(snapshot_from_dict(raw), Rules())
    assert d["spending"]["incomeDays"] == [
        {"date": "2026-03-02", "totalCents": 300000, "items": [{"merchant": "SYN EMPLOYER PAYROLL", "amountCents": 300000}]},
        {"date": "2026-03-05", "totalCents": 125, "items": [{"merchant": "INTEREST PAYMENT", "amountCents": 125}]},
    ]
    assert "incomeDays" not in build_dashboard(snapshot_from_dict(make_raw([])), Rules())[0]["spending"]
