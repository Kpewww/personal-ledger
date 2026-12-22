"""接入真实银行后暴露的识别问题：Plaid 类别、Zelle 收款人、预扣税、信用卡权益报销、甜品茶饮细分、
餐厅/外卖、商户规则、订阅自动识别、卡名与尾号、只拉取模式与每日刷新上限。全部为合成名字与金额。"""
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from finance_api.config import Settings
from finance_api.ledger.engine import build_dashboard
from finance_api.ledger.model import snapshot_from_dict
from finance_api.ledger.rules import Rules, parse_merchant_rules, parse_payees, rules_from_settings
from finance_api.ledger.subscriptions import build_subscriptions
from finance_api.sources.plaid_sync import to_ledger_transaction, zelle_counterparty

from conftest import make_raw


def plaid(tid, amount, *, name, detailed="", merchant=None, channel="in store", day="2026-03-02", **extra):
    primary = next((p for p in ("FOOD_AND_DRINK", "GENERAL_MERCHANDISE", "PERSONAL_CARE", "TRANSFER_OUT", "TRANSFER_IN",
                                "GOVERNMENT_AND_NON_PROFIT", "BANK_FEES", "TRAVEL", "INCOME", "LOAN_PAYMENTS")
                    if detailed.startswith(p)), detailed)
    return {"transaction_id": tid, "account_id": "card", "amount": amount, "date": day, "datetime": None,
            "pending": False, "pending_transaction_id": None, "iso_currency_code": "USD", "merchant_name": merchant,
            "name": name, "payment_channel": channel,
            "personal_finance_category": {"primary": primary, "detailed": detailed}, **extra}


def ledger(*plaid_txs, rules=None, cutoff="2026-03-06"):
    txs = []
    for t in plaid_txs:
        x = to_ledger_transaction(t)
        x["accountId"] = "card"
        txs.append(x)
    raw = make_raw([], cutoff=cutoff)
    raw["transactions"] = txs
    d, view = build_dashboard(snapshot_from_dict(raw), rules or Rules())
    return d, {dd.tx_id: dd for dd in view.decisions}, view


# ---------- Plaid 类别 ----------

def test_pfc_mapping_covers_gym_bank_fee_and_generic_food():
    _, dec, _ = ledger(
        plaid("gym", 45.00, name="合成健身房", detailed="PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS"),
        plaid("hair", 30.00, name="合成理发", detailed="PERSONAL_CARE_HAIR_AND_BEAUTY"),
        plaid("fee", 5.00, name="Monthly service fee", detailed="BANK_FEES_OTHER_BANK_FEES", channel="other"),
        plaid("food", 12.00, name="合成快餐", detailed="FOOD_AND_DRINK_FAST_FOOD"),
    )
    assert (dec["gym"].category, dec["hair"].category, dec["fee"].category, dec["food"].category) == \
        ("fitness", "personal_care", "fees", "dining")
    assert all(d.kind == "spend" for d in dec.values())


def test_tax_withholding_is_ignored_not_reviewed():
    d, dec, _ = ledger(plaid("tax", 0.37, name="Federal Withholding", detailed="", channel="other"))
    assert dec["tax"].kind == "ignored" and not d["issues"]


# ---------- Zelle 固定收款人 ----------

def test_zelle_counterparty_strips_reference():
    assert zelle_counterparty("Zelle payment to SYN PAYEE ZZ99abc12345") == "SYN PAYEE"
    assert zelle_counterparty("Zelle payment from Alex Synth Conf# 9f8e7d6c") == "Alex Synth"
    assert zelle_counterparty("Coffee") is None


def test_zelle_fixed_payees_match_aliases_case_insensitively():
    rules = Rules(fixed_payees={"Lan Dlord": "rent", "Utili Ty": "utilities", "Pho Ne": "phone"})
    _, dec, _ = ledger(
        plaid("rent", 1200.00, name="Zelle payment to LAN DLORD ZZ11aa22bb33", detailed="TRANSFER_OUT_ACCOUNT_TRANSFER", channel="other"),
        plaid("util", 88.00, name="Zelle payment to UTILI ZZ44cc55dd66", detailed="TRANSFER_OUT_ACCOUNT_TRANSFER", channel="other"),
        plaid("phone", 35.00, name="Zelle payment to Pho Ne ZZ77ee88ff99", detailed="TRANSFER_OUT_ACCOUNT_TRANSFER", channel="other"),
        plaid("other", 40.00, name="Zelle payment to Someone Else ZZ00gg11hh22", detailed="TRANSFER_OUT_ACCOUNT_TRANSFER", channel="other"),
        rules=rules,
    )
    assert (dec["rent"].kind, dec["rent"].category) == ("spend", "rent")
    assert (dec["util"].kind, dec["util"].category) == ("spend", "utilities")   # 银行截断成只有名
    assert (dec["phone"].kind, dec["phone"].category) == ("spend", "phone")
    assert dec["other"].kind == "review"                                         # 陌生收款人仍待核实


def test_payees_and_merchant_rules_come_from_settings():
    s = Settings(ledger_fixed_payees="SYN PAYEE=rent", ledger_merchant_rules="GYMCO=fitness;MART=dining:restaurant@<20")
    rules = rules_from_settings(s)
    assert rules.payee_category("syn payee x") == ("SYN PAYEE", "rent")
    assert rules.fixed_payees == {"SYN PAYEE": "rent"}                            # 代码里不带任何默认收款人
    assert parse_payees("A=rent; ;B=phone") == {"A": "rent", "B": "phone"}
    assert [r.max_cents for r in parse_merchant_rules("MART=dining:restaurant@<20")] == [2000]
    assert rules.fingerprint() != Rules().fingerprint()


def test_merchant_rule_with_amount_limit_moves_deli_purchase_to_dining():
    rules = Rules(merchant_rules=parse_merchant_rules("SYN MART=dining:restaurant@<20"))
    d, dec, _ = ledger(
        plaid("deli", 12.50, name="SYN MART #12", detailed="FOOD_AND_DRINK_GROCERIES"),
        plaid("big", 86.00, name="SYN MART #12", detailed="FOOD_AND_DRINK_GROCERIES"),
        rules=rules,
    )
    assert (dec["deli"].category, dec["deli"].breakdown) == ("dining", "餐厅")
    assert dec["big"].category == "groceries"


# ---------- 信用卡权益报销 ----------

def test_card_hotel_credit_offsets_travel():
    d, dec, _ = ledger(
        plaid("hotel", 300.00, name="SYN HOTEL", detailed="TRAVEL_LODGING", day="2026-03-01"),
        plaid("credit", -100.00, name="ANNUAL HOTEL CREDIT", detailed="", channel="other", day="2026-03-03"),
    )
    assert (dec["credit"].kind, dec["credit"].category, dec["credit"].amount_cents) == ("refund", "travel", -10000)
    travel = next(c for c in d["spending"]["categories"] if c["id"] == "travel")
    assert travel["netCents"] == 20000 and not d["issues"]


# ---------- 餐饮细分：餐厅 / 外卖 / 甜品茶饮 ----------

def test_dining_breakdown_restaurant_delivery_treats():
    d, dec, _ = ledger(
        plaid("rest", 30.00, name="SYN BISTRO", detailed="FOOD_AND_DRINK_RESTAURANT", channel="in store"),
        plaid("dd", 23.10, name="DD *DOORDASH SYNCAFE", merchant="DoorDash", detailed="FOOD_AND_DRINK_RESTAURANT", channel="online"),
        plaid("boba", 6.50, name="SYN BOBA TEA", detailed="FOOD_AND_DRINK_OTHER_FOOD_AND_DRINK"),
        plaid("coffee", 5.25, name="SYN ROASTERS", detailed="FOOD_AND_DRINK_COFFEE"),
        plaid("donut", 3.50, name="SYN DAILY DONUTS", detailed="FOOD_AND_DRINK_FAST_FOOD"),
        plaid("pickup", 18.00, name="SYN NOODLE HOUSE", detailed="FOOD_AND_DRINK_RESTAURANT", channel="online"),
    )
    dining = next(c for c in d["spending"]["categories"] if c["id"] == "dining")
    parts = {r["label"]: r["netCents"] for r in dining["breakdown"]}
    assert parts == {"餐厅": 4800, "外卖": 2310, "甜品茶饮": 1525}
    assert sum(parts.values()) == dining["netCents"]


# ---------- 订阅自动识别 ----------

def test_subscriptions_detected_from_transactions():
    def charge(i, day, cents, merchant, cat="entertainment"):
        return {"id": f"s{i}", "postedOn": day, "amountCents": cents, "category": cat, "channel": "card", "merchant": merchant}
    raw = make_raw([
        charge(1, "2025-12-05", 1599, "SynStream"), charge(2, "2026-01-05", 1599, "SynStream"),
        charge(3, "2026-02-05", 1599, "SynStream"), charge(4, "2026-03-05", 1599, "SynStream"),
        charge(5, "2026-02-01", 999, "SynCloud", "other"), charge(6, "2026-03-02", 999, "SynCloud", "other"),
        charge(7, "2025-03-01", 9900, "SynAnnual", "other"), charge(8, "2026-03-01", 9900, "SynAnnual", "other"),
        charge(9, "2025-11-01", 1800, "SynGym", "fitness"), charge(10, "2025-12-01", 1800, "SynGym", "fitness"),
        charge(11, "2026-01-01", 1800, "SynGym", "fitness"),                                    # 2 月起停扣
        charge(12, "2026-01-01", 150000, "SynLandlord", "rent"), charge(13, "2026-02-01", 150000, "SynLandlord", "rent"),
        charge(14, "2026-03-01", 150000, "SynLandlord", "rent"),                                # 房租不算订阅
    ], cutoff="2026-03-06", coverage=("2025-01-01", None))
    _, view = build_dashboard(snapshot_from_dict(raw), Rules())
    subs = build_subscriptions(view)
    assert [s["name"] for s in subs["monthly"]] == ["SynStream"] and subs["monthly"][0]["settled"] is True
    assert [s["name"] for s in subs["annual"]] == ["SynAnnual"]
    assert any(r.startswith("SynCloud") for r in subs["needsReview"])
    assert not any("SynGym" in r for r in subs["needsReview"]) and "SynLandlord" not in str(subs)


def _subs(charges, marks=(), coverage=("2025-01-01", None), cutoff="2026-03-06"):
    txs = [{"id": f"s{i}", "postedOn": day, "amountCents": cents, "category": cat, "channel": "card", "merchant": merchant}
           for i, (day, cents, merchant, cat) in enumerate(charges)]
    raw = make_raw(txs, cutoff=cutoff, coverage=coverage)
    _, view = build_dashboard(snapshot_from_dict(raw), Rules(subscription_marks=tuple(marks)))
    return build_subscriptions(view)


def test_long_stopped_subscriptions_leave_even_when_coverage_is_partial():
    # 某家银行覆盖只到 2 月底（部分覆盖），但 SynNotes 已经半年没扣：仍然按已停
    subs = _subs([("2025-07-10", 1000, "SynNotes", "other"), ("2025-08-10", 1000, "SynNotes", "other"),
                  ("2025-09-10", 1000, "SynNotes", "other"),
                  ("2024-05-01", 5000, "SynYearly", "other"), ("2025-05-01", 5000, "SynYearly", "other")],
                 coverage=("2024-01-01", "2026-02-28"))
    assert subs["monthly"] == [] and subs["annual"] == [{"key": "synyearly", "name": "SynYearly", "amountCents": 5000,
                                                        "lastPostedOn": "2025-05-01", "nextDueOn": "2026-05-01",
                                                        "settled": None}]
    assert {"key": "synnotes", "name": "SynNotes", "endsOn": None, "lastPostedOn": "2025-09-10"} in subs["cancelled"]
    old = _subs([("2023-05-01", 5000, "SynYearly", "other"), ("2024-05-01", 5000, "SynYearly", "other")])
    assert old["annual"] == []                                   # 年付超过一年零一个月没扣也算停了


def test_price_change_and_due_date():
    # 已知订阅服务改过价格（$20 → $200）仍按月付；本月还没到扣款日时给出 nextDueOn
    subs = _subs([("2025-12-20", 2000, "OpenAI ChatGPT", "other"), ("2026-01-20", 20000, "OpenAI ChatGPT", "other"),
                  ("2026-02-20", 20000, "OpenAI ChatGPT", "other")])
    row = subs["monthly"][0]
    assert (row["name"], row["amountCents"], row["settled"], row["nextDueOn"]) == ("ChatGPT", 20000, False, "2026-03-20")


def test_ai_subscriptions_group_by_brand_and_count_as_subscriptions(caplog):
    import logging
    from finance_api.config import Settings as S
    rules = rules_from_settings(S())
    raw = make_raw([
        {"id": "o1", "postedOn": "2026-01-15", "amountCents": 2000, "merchant": "OpenAI", "description": "OPENAI *CHATGPT SUBSCR",
         "channel": "card", "category": "other"},
        {"id": "o2", "postedOn": "2026-02-15", "amountCents": 2000, "merchant": None, "description": "CHATGPT SUBSCRIPTION 4471",
         "channel": "card", "category": "other"},
        {"id": "c1", "postedOn": "2026-02-20", "amountCents": 2000, "merchant": "Claude.ai", "description": "CLAUDE.AI SUBSCRIPTION",
         "channel": "card", "category": None},
        {"id": "b1", "postedOn": "2026-02-21", "amountCents": 900, "merchant": "Claudette Bakery", "description": "CLAUDETTE BAKERY",
         "channel": "card", "category": "dining"},
    ], cutoff="2026-03-06", coverage=("2025-01-01", None))
    _, view = build_dashboard(snapshot_from_dict(raw), rules)
    dec = {d.tx_id: d for d in view.decisions}
    assert dec["o1"].category == dec["c1"].category == "subscriptions"     # 名单直接归“订阅”，不再待核实
    with caplog.at_level(logging.INFO, logger="finance_api.subscriptions"):
        subs = build_subscriptions(view)
    assert [(r["name"], r["nextDueOn"]) for r in subs["monthly"]] == [("ChatGPT", "2026-03-15")]   # 两种写法归成一组
    assert any(i["key"] == "claude" for i in subs["reviewItems"])          # 只扣过一次：待确认，可直接标记
    assert "claudette" not in str(subs).lower()


def test_manual_marks_override_detection():
    charges = [("2026-01-05", 1599, "SynStream", "entertainment"), ("2026-02-05", 1599, "SynStream", "entertainment"),
               ("2026-03-05", 1599, "SynStream", "entertainment"), ("2026-03-02", 999, "SynTool", "other"),
               ("2026-02-03", 4000, "SynShop", "shopping"), ("2026-03-03", 4000, "SynShop", "shopping"),
               ("2026-01-04", 4000, "SynShop", "shopping")]
    marks = [("synstream", "stopped", None, None, None, "2026-02-10"),        # 标记停了，但 3 月又扣了
             ("syntool", "active", "Syn Tool Pro", "monthly", None, "2026-03-03"),
             ("synshop", "ignore", None, None, None, "2026-03-03"),
             ("synmanual", "active", "Syn Manual", "annual", 12000, "2026-03-03"),
             ("synold", "stopped", "Syn Old", None, None, "2026-01-01")]
    subs = _subs(charges, marks)
    monthly = {r["key"]: r for r in subs["monthly"]}
    assert set(monthly) == {"synstream", "syntool"} and monthly["syntool"]["name"] == "Syn Tool Pro"
    assert any(i["key"] == "synstream" and "又扣了" in i["text"] for i in subs["reviewItems"])
    assert subs["annual"] == [{"key": "synmanual", "name": "Syn Manual", "amountCents": 12000, "lastPostedOn": None,
                               "nextDueOn": None, "settled": False}]
    assert "synshop" not in str(subs)
    assert {"key": "synold", "name": "Syn Old", "endsOn": "2026-01-01", "lastPostedOn": None} in subs["cancelled"]
    assert subs["needsReview"] == [i["text"] for i in subs["reviewItems"]]


def test_subscription_mark_endpoint_validates_and_feeds_rules(tmp_path):
    from finance_api.ai_labels import rules_for_user
    from finance_api.api.app import create_app
    from finance_api.db.session import migrate
    url = f"sqlite:///{tmp_path / 'sm.sqlite'}"
    migrate(url)
    s = Settings(database_url=url, demo_mode=True, serverless=True)
    app = create_app(s)
    from conftest import demo_raw
    from finance_api.config import DEMO_USER_ID
    from finance_api.store import ensure_user, publish_snapshot
    with app.state.Session() as db:
        ensure_user(db, DEMO_USER_ID, "test")
        publish_snapshot(db, DEMO_USER_ID, snapshot_from_dict(demo_raw()), Rules())
        db.commit()
    c = TestClient(app)
    hdr = {"Idempotency-Key": "k1"}
    ok = c.post("/api/v1/subscriptions/marks", json={"action": "stopped", "name": "Syn Notes 123"}, headers=hdr)
    assert ok.status_code == 200 and ok.json()["mark"]["key"] == "syn notes"
    assert c.post("/api/v1/subscriptions/marks", json={"action": "pause", "key": "x"},
                  headers={"Idempotency-Key": "k2"}).status_code == 400
    assert c.post("/api/v1/subscriptions/marks", json={"action": "active", "name": "123"},
                  headers={"Idempotency-Key": "k3"}).status_code == 400          # 名字里没有字母
    with app.state.Session() as db:
        assert [m[:2] for m in rules_for_user(db, DEMO_USER_ID, s).subscription_marks] == [("syn notes", "stopped")]
    assert c.delete("/api/v1/subscriptions/marks/syn%20notes").status_code == 204
    with app.state.Session() as db:
        assert rules_for_user(db, DEMO_USER_ID, s).subscription_marks == ()


# ---------- 卡名与尾号 ----------

def test_card_label_uses_official_name_and_last4(tmp_path):
    from finance_api.crypto import TokenVault, generate_key
    from finance_api.db.session import migrate
    from finance_api.api.app import create_app
    from finance_api.plaid_service import sandbox_link, build_connected_raw, _store_accounts
    from finance_api.store import ensure_user
    from fake_plaid import FakePlaid

    url = f"sqlite:///{tmp_path / 'm.sqlite'}"
    migrate(url)
    settings = Settings(database_url=url, plaid_client_id="client-id-synthetic", plaid_secret="proxy-injected",
                        token_encryption_key=generate_key())
    app = create_app(settings)
    fake = FakePlaid()
    fake.accounts[1].update(official_name="Synthetic Rewards Card", mask="9876")
    app.state.plaid_client = fake.client()
    now = datetime(2026, 3, 7, 18, tzinfo=timezone.utc)
    with app.state.Session() as db:
        ensure_user(db, "u", "owner")
        conn = sandbox_link(db, app.state.plaid_client, TokenVault(settings.token_encryption_key), settings, "u",
                            "ins_109508", None, None, now=now)
        _store_accounts(db, conn.id, {"accounts": fake.accounts})
        db.commit()
        raw = build_connected_raw(db, "u", settings, now)
    labels = [a["label"] for c in raw["connections"] for a in c["accounts"]]
    assert "Synthetic Rewards Card · 尾号 9876" in labels and "First Platypus Bank Checking" in labels   # 存款账户写成“银行 + 类型”


# ---------- 只拉取模式与每日刷新上限 ----------

@pytest.fixture
def sync_env(tmp_path):
    from finance_api.api.app import create_app
    from finance_api.api.auth import issue_session
    from finance_api.db.models import SourceConnection
    from finance_api.db.session import migrate
    from finance_api.store import ensure_user, publish_snapshot
    url = f"sqlite:///{tmp_path / 's.sqlite'}"
    migrate(url)
    app = create_app(Settings(database_url=url, cookie_secure=False, plaid_refresh_daily_limit=2))
    with app.state.Session() as db:
        ensure_user(db, "u", "owner")
        publish_snapshot(db, "u", snapshot_from_dict(make_raw([])), Rules())
        db.add(SourceConnection(id="p1", user_id="u", institution="合成银行", source_kind="snapshot", can_request_update=True))
        token = issue_session(db, "u", 1)
        db.commit()
    c = TestClient(app)
    c.cookies.set("finance_session", token)
    return c


def test_pull_mode_allowed_without_refresh_capability(sync_env):
    c = sync_env
    r = c.post("/api/v1/sync-jobs", json={"connectionId": "c1", "mode": "pull"}, headers={"Idempotency-Key": "p"})
    assert r.status_code == 202 and r.json()["status"] == "no_changes"
    r = c.post("/api/v1/sync-jobs", json={"connectionId": "c1"}, headers={"Idempotency-Key": "r"})
    assert r.status_code == 409                                              # 固定快照不能请银行更新
    r = c.post("/api/v1/sync-jobs", json={"connectionId": "c1", "mode": "x"}, headers={"Idempotency-Key": "x"})
    assert r.status_code == 400
    r = c.post("/api/v1/sync-jobs", json={"connectionId": "c1", "extra": 1}, headers={"Idempotency-Key": "e"})
    assert r.status_code == 400


def test_refresh_daily_limit(sync_env):
    c = sync_env
    codes = [c.post("/api/v1/sync-jobs", json={"connectionId": "p1"}, headers={"Idempotency-Key": f"k{i}"}).status_code
             for i in range(3)]
    assert codes == [202, 202, 429]
    r = c.post("/api/v1/sync-jobs", json={"connectionId": "p1", "mode": "pull"}, headers={"Idempotency-Key": "pull"})
    assert r.status_code == 202                                              # 拉取不占刷新名额


# ---------- 逐日明细 ----------

def test_day_items_sum_to_daily_category_net():
    raw = make_raw([
        {"postedOn": "2026-03-02", "amountCents": 1200, "category": "dining", "channel": "card", "merchant": "合成店 A"},
        {"postedOn": "2026-03-02", "amountCents": 3400, "category": "groceries", "channel": "card", "merchant": "合成店 B"},
        {"id": "src", "postedOn": "2026-03-03", "amountCents": 2000, "category": "shopping", "channel": "card", "merchant": "合成店 C"},
        {"postedOn": "2026-03-04", "amountCents": -500, "refundOf": "src", "channel": "card", "merchant": "合成店 C"},
    ])
    d, _ = build_dashboard(snapshot_from_dict(raw), Rules())
    items = {x["date"]: x["items"] for x in d["spending"]["dayItems"]}
    assert [i["merchant"] for i in items["2026-03-02"]] == ["合成店 B", "合成店 A"]
    assert items["2026-03-04"][0]["amountCents"] == -500


# ---------- 退款自动配对、待核实合并、熟食区提示 ----------

def multi_account_ledger(rows, rules=None, cutoff="2026-03-06"):
    """rows: (plaid 交易, 账户 id)。"""
    txs = []
    for t, account in rows:
        x = to_ledger_transaction(t)
        x["accountId"] = account
        txs.append(x)
    raw = make_raw([], cutoff=cutoff)
    raw["transactions"] = txs
    d, view = build_dashboard(snapshot_from_dict(raw), rules or Rules())
    return d, {dd.tx_id: dd for dd in view.decisions}, view


SHOP = "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"


def test_refund_auto_pairs_same_account_and_merchant():
    d, dec, _ = multi_account_ledger([
        (plaid("buy1", 40.00, name="SYN STORE #123", merchant="Syn Store", detailed=SHOP, day="2026-02-10"), "card"),
        (plaid("buy2", 25.00, name="SYN STORE #456", merchant="Syn Store", detailed=SHOP, day="2026-03-01"), "card"),
        (plaid("ret1", -25.00, name="SYN STORE RETURN", merchant="Syn Store", detailed=SHOP, day="2026-03-03"), "card"),
        (plaid("ret2", -30.00, name="SYN STORE RETURN", merchant="Syn Store", detailed=SHOP, day="2026-03-04"), "card"),
        (plaid("ret3", -10.00, name="SYN STORE RETURN", merchant="Syn Store", detailed=SHOP, day="2026-03-05"), "card"),
        (plaid("other", -5.00, name="SYN STORE RETURN", merchant="Syn Store", detailed=SHOP, day="2026-03-05"), "chk"),
    ])
    # 金额相同的优先；部分退款配到额度还够的那笔；同一笔支出不会被冲减超过原额
    assert (dec["ret1"].kind, dec["ret1"].category) == ("refund", "shopping") and "2026-03-01" in dec["ret1"].reason
    assert dec["ret2"].kind == "refund" and "2026-02-10" in dec["ret2"].reason      # 40 剩 10
    assert dec["ret3"].kind == "refund" and "2026-02-10" in dec["ret3"].reason      # 用掉剩下的 10
    assert dec["other"].kind == "review"                                             # 别的账户不配
    assert d["month"]["categoryNetCents"] == 2500 - 2500 - 3000 - 1000


def test_refund_larger_than_any_purchase_stays_unmatched():
    d, dec, _ = ledger(
        plaid("buy", 10.00, name="SYN SHOP", merchant="Syn Shop", detailed=SHOP, day="2026-03-01"),
        plaid("ret", -50.00, name="SYN SHOP", merchant="Syn Shop", detailed=SHOP, day="2026-03-02"),
        plaid("old", 80.00, name="SYN SHOP", merchant="Syn Shop", detailed=SHOP, day="2025-09-01"),
    )
    assert dec["ret"].kind == "review"
    assert any("没找到" in i["text"] for i in d["issues"] if i["kind"] == "refund_unmatched")


def test_review_items_merge_per_merchant():
    d, dec, _ = ledger(*[plaid(f"x{i}", 10.00 + i, name=f"SYN UNKNOWN {i:04d}", merchant="Syn Unknown",
                               detailed="", channel="other", day=f"2026-03-0{i + 1}") for i in range(3)],
                       plaid("y", 7.00, name="ANOTHER THING", merchant="Another Thing", detailed="", channel="other"))
    reviews = [i for i in d["issues"] if i["kind"] == "classification"]
    assert len(reviews) == 2
    merged = next(i for i in reviews if i["text"].startswith("Syn Unknown"))
    assert "共 3 笔" in merged["text"] and "3/1–3/3" in merged["text"] and merged["amountCents"] == 1000 + 1100 + 1200
    assert all(dec[f"x{i}"].kind == "review" for i in range(3))   # 合并只影响显示，不改判定


def test_deli_hint_for_small_purchases_at_food_hall_grocers():
    GRO = "FOOD_AND_DRINK_GROCERIES"
    rows = [plaid("a", 12.50, name="T&T SUPERMARKET #1", merchant="T&T Supermarket", detailed=GRO),
            plaid("b", 18.00, name="T&T SUPERMARKET #1", merchant="T&T Supermarket", detailed=GRO, day="2026-03-03"),
            plaid("c", 95.00, name="T&T SUPERMARKET #1", merchant="T&T Supermarket", detailed=GRO),
            plaid("d", 9.00, name="SYN CORNER MART", merchant="Syn Corner Mart", detailed=GRO)]
    d, dec, _ = ledger(*rows)
    hints = [i for i in d["issues"] if "熟食区" in i["text"]]
    assert len(hints) == 1 and "2 笔" in hints[0]["text"] and hints[0]["amountCents"] == 3050
    assert hints[0]["includedInSpending"] is True and hints[0]["currentImpactCents"] == 0
    assert all(dec[k].category == "groceries" and dec[k].kind == "spend" for k in "abcd")   # 照常计入杂货
    # 本人设了商户规则后，命中的交易改到餐饮，不再提示
    ruled = Rules(merchant_rules=parse_merchant_rules("T&T=dining:restaurant@<20"))
    d2, dec2, _ = ledger(*rows, rules=ruled)
    assert dec2["a"].category == "dining" and not [i for i in d2["issues"] if "熟食区" in i["text"]]


def test_issue_stats_have_no_merchant_names():
    from finance_api.ledger.engine import issue_stats
    _, _, view = ledger(plaid("x", 10.00, name="SYN SECRET SHOP", merchant="Syn Secret Shop",
                              detailed="TRANSFER_OUT_WITHDRAWAL", channel="other"))
    stats = issue_stats(view, date(2026, 3, 6))
    assert sum(stats.values()) == 1
    key = next(iter(stats))
    assert "TRANSFER_OUT_WITHDRAWAL" in key and "secret" not in key.lower() and "10" not in key


def test_deli_hint_settings_from_env(monkeypatch):
    monkeypatch.setenv("LEDGER_DELI_HINTS", "Syn Food Hall, Other Hall")
    monkeypatch.setenv("LEDGER_DELI_HINT_MAX", "30")
    r = rules_from_settings(Settings.from_env())
    assert r.deli_hint_merchants == ("Syn Food Hall", "Other Hall") and r.deli_hint_max_cents == 3000
    assert r.deli_hint("SYN FOOD HALL #9") == "Syn Food Hall" and r.deli_hint("Syn Foods") is None


def test_auto_pair_to_non_spend_falls_back_to_normal_inflow():
    _, dec, _ = ledger(
        plaid("out", 30.00, name="SYN UNSURE", merchant="Syn Unsure", detailed="", day="2026-03-01"),
        plaid("back", -30.00, name="SYN UNSURE", merchant="Syn Unsure", detailed=SHOP, day="2026-03-02"),
    )
    assert dec["out"].kind == "review"                       # 原支出待核实，不能拿来冲减
    assert dec["back"].kind == "review" and "配对" not in dec["back"].reason.replace("未配对", "")


def test_seven_eleven_small_purchases_count_as_drinks():
    s = Settings()
    rules = rules_from_settings(s)
    GM = "GENERAL_MERCHANDISE_CONVENIENCE_STORES"
    _, dec, _ = ledger(plaid("cola", 3.99, name="7-ELEVEN 12345", merchant="7-Eleven", detailed=GM),
                       plaid("big", 40.00, name="7-ELEVEN 12345", merchant="7-Eleven", detailed=GM),
                       rules=rules)
    assert (dec["cola"].category, dec["cola"].breakdown) == ("dining", "甜品茶饮")
    assert dec["big"].category == "shopping"                                   # 超过 $15 仍按 Plaid 类别
    # 本人在环境变量里写的规则优先于内置默认
    mine = rules_from_settings(Settings(ledger_merchant_rules="7-ELEVEN=groceries"))
    _, dec2, _ = ledger(plaid("cola", 3.99, name="7-ELEVEN 12345", merchant="7-Eleven", detailed=GM), rules=mine)
    assert dec2["cola"].category == "groceries"


def test_groceries_break_down_by_merchant_and_coverage_issue_names_the_bank():
    GRO = "FOOD_AND_DRINK_GROCERIES"
    d, _, _ = ledger(plaid("a", 30.00, name="SYN MART #123", merchant="Syn Mart #123", detailed=GRO),
                     plaid("b", 20.00, name="OTHER SYN GROCER", merchant="Other Syn Grocer", detailed=GRO))
    parts = {p["label"] for c in d["spending"]["categories"] if c["id"] == "groceries" for p in c["breakdown"]}
    assert parts == {"Syn Mart", "Other Syn Grocer"}                      # 不再合成“其他已核实杂货”
    raw = make_raw([], cutoff="2026-03-06", coverage=("2026-01-01", "2026-03-04"))
    dash, _ = build_dashboard(snapshot_from_dict(raw), Rules())
    texts = [i["text"] for i in dash["issues"] if i["kind"] == "coverage"]
    assert texts and all("数据截至 2026-03-04" in t for t in texts)


def test_merchant_directory_classifies_well_known_chains_without_the_model():
    rules = rules_from_settings(Settings())
    _, dec, _ = ledger(
        plaid("sb", 6.50, name="STARBUCKS STORE 1234", merchant="Starbucks", detailed="GENERAL_SERVICES_OTHER"),
        plaid("gas", 45.00, name="CHEVRON 0098765", merchant="Chevron", detailed="GENERAL_SERVICES_OTHER"),
        plaid("egg", 9.00, name="EGGSHELL CAFE", merchant="Eggshell Cafe", detailed="FOOD_AND_DRINK_RESTAURANT"),
        rules=rules)
    assert (dec["sb"].category, dec["sb"].breakdown) == ("dining", "甜品茶饮")
    assert dec["sb"].reason == "常见商户名单：STARBUCKS → 餐饮"
    assert dec["gas"].category == "transport"
    assert dec["egg"].category == "dining" and "名单" not in dec["egg"].reason   # 整词匹配，SHELL 不会命中 EGGSHELL
    # 本人规则优先于名单；EXTRA 变量追加的规则同样生效
    mine = rules_from_settings(Settings(ledger_merchant_rules="STARBUCKS=groceries"))
    _, dec2, _ = ledger(plaid("sb", 6.50, name="STARBUCKS 1", merchant="Starbucks"), rules=mine)
    assert dec2["sb"].category == "groceries" and dec2["sb"].reason.startswith("本人设定的商户规则")


def test_extra_merchant_rules_env_is_merged(monkeypatch):
    monkeypatch.setenv("LEDGER_MERCHANT_RULES", "SYN GYM=fitness")
    monkeypatch.setenv("LEDGER_MERCHANT_RULES_EXTRA", "SYN NOODLE=dining:restaurant")
    monkeypatch.setenv("LEDGER_MERCHANT_RULES_EXTRA__PAT", "SYN TEA=dining:treats")
    monkeypatch.setenv("OWNER_USER_ID", "owner")
    s = Settings.from_env()
    assert s.ledger_merchant_rules == "SYN GYM=fitness;SYN NOODLE=dining:restaurant"
    assert s.for_user("pat").ledger_merchant_rules == "SYN TEA=dining:treats"


def test_multi_use_merchants_are_flagged_and_use_bank_category():
    rules = rules_from_settings(Settings())
    _, dec, _ = ledger(
        plaid("gas", 38.00, name="7-ELEVEN 12345", merchant="7-Eleven", detailed="TRANSPORTATION_GAS"),
        plaid("cola", 2.99, name="7-ELEVEN 12345", merchant="7-Eleven", detailed="GENERAL_MERCHANDISE_CONVENIENCE_STORES"),
        plaid("tgt", 25.00, name="TARGET 00012345", merchant="Target", detailed="GENERAL_MERCHANDISE_SUPERSTORES"),
        rules=rules)
    assert dec["gas"].category == "transport" and "多用途商户 7-ELEVEN" in dec["gas"].reason
    assert "按银行给的类别归为交通" in dec["gas"].reason and "收据" in dec["gas"].reason
    assert dec["cola"].category == "dining" and "常见商户名单" in dec["cola"].reason and "多用途" in dec["cola"].reason
    assert dec["tgt"].category == "shopping" and "多用途商户 TARGET" in dec["tgt"].reason


def test_card_labels_use_short_names():
    from finance_api.plaid_service import account_label, parse_card_nicknames
    nick = parse_card_nicknames("0001=Mine;bad;0002=")
    assert nick == {"0001": "Mine"}
    assert account_label("Chase Sapphire Preferred", "0003") == "CSP · 0003"
    assert account_label("Freedom Unlimited", "0004") == "CFU · 0004"
    assert account_label("Freedom Flex", "0005") == "CFF · 0005"
    assert account_label("Prime Visa", "0006") == "Amazon · 0006"
    assert account_label("Some Card", "0001", nick) == "Mine · 0001"              # 本人指定的优先
    assert account_label("Synthetic Rewards Card", "9876") == "Synthetic Rewards Card · 尾号 9876"
    assert account_label("合成支票", None) == "合成支票"


def test_card_nicknames_per_user(monkeypatch):
    monkeypatch.setenv("OWNER_USER_ID", "owner")
    monkeypatch.setenv("LEDGER_CARD_NICKNAMES", "0001=Mine")
    monkeypatch.setenv("LEDGER_CARD_NICKNAMES__PAT", "0002=Hers")
    s = Settings.from_env()
    assert s.for_user("owner").ledger_card_nicknames == "0001=Mine"
    assert s.for_user("pat").ledger_card_nicknames == "0002=Hers"


def test_credit_limit_and_pending_card_charges_in_net_worth():
    accounts = [
        {"id": "chk", "label": "支票", "kind": "cash", "sourceBalanceCents": 500000},
        {"id": "card", "label": "CSP · 0001", "kind": "credit_card", "sourceBalanceCents": 120000, "creditLimitCents": 1200000},
        {"id": "card2", "label": "CFU · 0002", "kind": "credit_card", "sourceBalanceCents": 30000},
    ]
    raw = make_raw([
        {"id": "p1", "postedOn": "2026-03-05", "amountCents": 5000, "status": "pending", "category": "dining", "channel": "card"},
        {"id": "p2", "postedOn": "2026-03-04", "amountCents": 2000, "status": "pending", "category": "dining", "channel": "card"},
        {"id": "x2", "postedOn": "2026-03-05", "amountCents": 2000, "category": "dining", "channel": "card",
         "pendingTransactionId": "p2"},                                             # p2 已入账，不再重复算
        {"id": "p3", "postedOn": "2026-03-05", "amountCents": 9900, "status": "pending", "accountId": "chk",
         "category": "shopping", "channel": "card"},                                # 支票账户的待入账单独计
    ], accounts=accounts)
    d, _ = build_dashboard(snapshot_from_dict(raw), Rules())
    assert d["pendingCardChargesCents"] == 5000 and d["pendingCashChargesCents"] == 9900
    assert d["netWorthCents"] == 500000 - 120000 - 30000 - 5000 - 9900
    acc = {a["label"]: a for c in d["connections"] for a in c["accounts"]}
    assert acc["CSP · 0001"]["creditLimitCents"] == 1200000 and "creditLimitCents" not in acc["CFU · 0002"]
    assert "creditLimitCents" not in acc["支票"]


def test_pending_on_checking_also_reduces_net_worth_and_deposit_labels():
    from finance_api.plaid_service import _disambiguate, account_label, bank_short
    accounts = [{"id": "chk", "label": "支票", "kind": "cash", "sourceBalanceCents": 500000},
                {"id": "card", "label": "卡", "kind": "credit_card", "sourceBalanceCents": 10000}]
    raw = make_raw([
        {"id": "p1", "postedOn": "2026-03-05", "amountCents": 9900, "status": "pending", "accountId": "chk",
         "category": "shopping", "channel": "card"},
        {"id": "p2", "postedOn": "2026-03-05", "amountCents": 1000, "status": "pending", "category": "dining", "channel": "card"},
    ], accounts=accounts)
    d, _ = build_dashboard(snapshot_from_dict(raw), Rules())
    assert (d["pendingCardChargesCents"], d["pendingCashChargesCents"]) == (1000, 9900)
    assert d["netWorthCents"] == 500000 - 10000 - 1000 - 9900
    assert bank_short("Bank of America") == "BOA" and bank_short("Chase") == "Chase" and bank_short("Plaid 机构") is None
    assert account_label("Adv SafeBalance Banking", "0001", None, "Bank of America", "checking") == "BOA Checking"
    assert account_label("CHASE SAVINGS", "0002", None, "Chase", "savings") == "Chase Savings"
    assert account_label("Chase Sapphire Preferred", "0003", None, "Chase", "credit card") == "CSP · 0003"
    assert account_label("Odd Account", "0004", None, "Plaid 机构", "checking") == "Odd Account · 尾号 0004"
    rows = [{"id": "a", "label": "Chase Checking"}, {"id": "b", "label": "Chase Checking"}, {"id": "c", "label": "Chase Savings"}]
    _disambiguate(rows, {"a": "0001", "b": "0002", "c": "0003"})
    assert [r["label"] for r in rows] == ["Chase Checking · 0001", "Chase Checking · 0002", "Chase Savings"]
