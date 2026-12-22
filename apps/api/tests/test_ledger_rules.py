"""requirements.md §3 的逐条用例。金额全部为合成数据。"""
from finance_api.ledger.engine import build_dashboard
from finance_api.ledger.model import snapshot_from_dict
from finance_api.ledger.rules import Rules
from finance_api.ledger.classify import classify_all
from finance_api.ledger.checks import verify
from finance_api.ledger.subscriptions import build_subscriptions
from finance_api.ledger.engine import LedgerView

from conftest import demo_raw, load, make_raw

# 合成收款人（代码默认不带任何人的名字，真实值只放在运行环境）
SYN_PAYEES = {"Ross": "rent", "Mia Fox": "utilities", "Paul Ngo": "phone"}
RULES = Rules(self_names=frozenset({"本人"}), fixed_payees=SYN_PAYEES)


def run(raw, rules=RULES):
    snap = snapshot_from_dict(raw)
    dashboard, view = build_dashboard(snap, rules)
    verify(dashboard, view)
    return dashboard, {d.tx_id: d for d in view.decisions}


def spend(day, cents, category="groceries", **kw):
    return {"postedOn": f"2026-03-{day:02d}", "amountCents": cents, "category": category, "merchant": "合成商户", "channel": "card", **kw}


def issue_kinds(dashboard):
    return [i["kind"] for i in dashboard["issues"]]


# ---------- 首个验收例 ----------

def test_demo_snapshot_reproduces_contract_examples_exactly():
    dashboard, view = build_dashboard(snapshot_from_dict(demo_raw()), Rules())
    assert dashboard == load("dashboard")
    assert build_subscriptions(view) == load("subscriptions")
    month, sp = dashboard["month"], dashboard["spending"]
    assert month["personalNetCents"] == 10000          # 3 月 1–6 日累计 $100.00
    assert sp["pieDenominatorCents"] == 11500           # 正扇区 $115.00
    assert sp["negativeCategoryNetCents"] == -500       # 负分类 −$5.00
    assert month["zelleSplitCents"] == 1000             # Zelle $10.00
    assert dashboard["week"]["personalNetCents"] == 12000
    assert (dashboard["outstandingCreditCardCents"], dashboard["creditOverpaymentCents"]) == (12000, 2000)
    assert (dashboard["assetsCents"], dashboard["liabilitiesCents"], dashboard["netWorthCents"]) == (142000, 12000, 129200)
    assert dashboard["pendingCardChargesCents"] == 800      # 卡上待入账 $8 也算欠的钱
    assert dashboard["year"]["personalNetCents"] == 42850 and dashboard["year"]["period"]["from"] == "2026-01-01"


# ---------- 交易判定 ----------

def test_same_amount_independent_spends_are_not_deduplicated():
    d, _ = run(make_raw([spend(2, 1234), spend(2, 1234)]))
    assert d["month"]["categoryNetCents"] == 2468


def test_explicit_duplicate_counts_once():
    d, dec = run(make_raw([
        {"id": "a", "postedOn": "2026-03-01", "amountCents": 150000, "channel": "zelle", "counterparty": "Ross", "accountId": "chk"},
        {"id": "b", "postedOn": "2026-03-01", "amountCents": 150000, "channel": "zelle", "counterparty": "Ross", "accountId": "chk", "duplicateOf": "a"},
    ]))
    assert dec["a"].category == "rent" and dec["b"].kind == "superseded"
    assert d["month"]["categoryNetCents"] == 150000


def test_cross_month_refund_makes_category_negative():
    d, dec = run(make_raw([
        {"id": "buy", "postedOn": "2026-02-10", "amountCents": 3000, "category": "shopping", "channel": "card"},
        {"id": "ref", "postedOn": "2026-03-03", "amountCents": -3000, "refundOf": "buy", "channel": "card"},
        spend(3, 1000, "dining"),
    ]))
    assert dec["ref"].kind == "refund" and dec["ref"].category == "shopping"
    cats = {c["id"]: c["netCents"] for c in d["spending"]["categories"]}
    assert cats == {"dining": 1000, "shopping": -3000}
    assert d["spending"]["pieDenominatorCents"] == 1000
    assert d["month"]["personalNetCents"] == -2000


def test_unmatched_refund_goes_to_review_not_totals():
    d, dec = run(make_raw([spend(2, 1000), {"id": "r", "postedOn": "2026-03-03", "amountCents": -400, "refundOf": "missing", "channel": "card"}]))
    assert dec["r"].kind == "review"
    assert d["month"]["categoryNetCents"] == 1000
    issue = d["issues"][0]
    assert issue["kind"] == "refund_unmatched" and issue["amountCents"] == -400 and issue["currentImpactCents"] == 0


def test_pending_excluded_and_superseded_by_posted():
    d, dec = run(make_raw([
        {"id": "p1", "status": "pending", "amountCents": 900, "category": "dining", "description": "合成挂账"},
        {"id": "p2", "status": "pending", "amountCents": 500, "category": "dining", "description": "合成挂账二"},
        spend(4, 900, "dining", pendingTransactionId="p1"),
    ]))
    assert dec["p1"].kind == "superseded" and dec["p2"].kind == "pending"
    assert d["month"]["categoryNetCents"] == 900
    assert d["issues"] == [{"kind": "pending", "text": "合成挂账二，尚无已入账记录。", "amountCents": 500,
                            "includedInSpending": False, "currentImpactCents": 0}]


def test_zelle_split_only_offsets_total_not_categories():
    d, dec = run(make_raw([
        spend(1, 6000, "dining"),
        {"id": "z", "postedOn": "2026-03-02", "amountCents": -2000, "channel": "zelle", "counterparty": "合成朋友", "accountId": "chk"},
    ]))
    assert dec["z"].kind == "split"
    assert d["month"]["categoryNetCents"] == 6000 and d["month"]["zelleSplitCents"] == 2000
    assert d["month"]["personalNetCents"] == 4000
    assert d["spending"]["categories"][0]["netCents"] == 6000
    cur = d["spending"]["series"][0]["points"]
    assert [p["cumulativeCents"] for p in cur[:2]] == [6000, 4000]


def test_zelle_self_transfer_and_unclear_sender():
    _, dec = run(make_raw([
        {"id": "self", "postedOn": "2026-03-02", "amountCents": -2000, "channel": "zelle", "counterparty": "本人", "accountId": "chk"},
        {"id": "blank", "postedOn": "2026-03-02", "amountCents": -2000, "channel": "zelle", "counterparty": "", "accountId": "chk"},
        {"id": "out", "postedOn": "2026-03-02", "amountCents": 2000, "channel": "zelle", "counterparty": "合成陌生人", "accountId": "chk"},
    ]))
    assert dec["self"].kind == "ignored"
    assert dec["blank"].kind == "review" and dec["blank"].issue.kind == "ownership"
    assert dec["out"].kind == "review"


def test_fixed_payees_direction_and_near_names():
    d, dec = run(make_raw([
        {"id": "rent", "postedOn": "2026-03-01", "amountCents": 180000, "channel": "zelle", "counterparty": "Ross", "accountId": "chk"},
        {"id": "util", "postedOn": "2026-03-02", "amountCents": 9000, "channel": "zelle", "counterparty": "Mia Fox", "accountId": "chk"},
        {"id": "phone", "postedOn": "2026-03-02", "amountCents": 4000, "channel": "zelle", "counterparty": "Paul Ngo", "accountId": "chk"},
        {"id": "back", "postedOn": "2026-03-03", "amountCents": -5000, "channel": "zelle", "counterparty": "Ross", "accountId": "chk"},
        {"id": "near", "postedOn": "2026-03-03", "amountCents": 4000, "channel": "zelle", "counterparty": "Paul N", "accountId": "chk"},
    ]))
    assert (dec["rent"].category, dec["util"].category, dec["phone"].category) == ("rent", "utilities", "phone")
    assert dec["back"].kind == "review" and dec["near"].kind == "review"
    assert d["month"]["categoryNetCents"] == 193000 and d["month"]["zelleSplitCents"] == 0


def test_transfers_card_payments_excluded_silently():
    d, dec = run(make_raw([
        spend(2, 1000),
        {"id": "pay", "postedOn": "2026-03-03", "amountCents": 50000, "nature": "card_payment", "accountId": "chk", "channel": "ach"},
        {"id": "own", "postedOn": "2026-03-03", "amountCents": 50000, "nature": "own_transfer", "accountId": "chk", "channel": "transfer"},
        {"id": "own2", "postedOn": "2026-03-03", "amountCents": 20000, "channel": "transfer", "counterparty": "本人", "accountId": "chk"},
    ]))
    assert {dec[k].kind for k in ("pay", "own", "own2")} == {"ignored"}
    assert d["month"]["categoryNetCents"] == 1000 and d["issues"] == []


def test_large_tuition_and_vehicle_rules():
    d, dec = run(make_raw([
        spend(1, 1_000_001, "shopping", id="big"),
        spend(1, 1_000_000, "shopping", id="exact"),
        spend(1, 1_000_000, "shopping", id="exact_nd", nature="non_daily"),
        spend(1, 1_000_000, "shopping", id="exact_d", nature="daily"),
        spend(2, 2_000_000, "other", id="tuition", nature="tuition"),
        spend(2, 2_500_000, "transport", id="car", nature="vehicle_purchase"),
        spend(2, 2_500_000, "transport", id="car_ok", nature="vehicle_purchase", natureEvidence="本人确认的购车合同"),
    ]))
    assert dec["big"].kind == "excluded"
    assert dec["exact"].kind == "review"          # 恰好 $10,000 需判断性质
    assert dec["exact_nd"].kind == "excluded"
    assert dec["exact_d"].kind == "spend"
    assert dec["tuition"].kind == "excluded"
    assert dec["car"].kind == "review"            # 购车须有确认依据
    assert dec["car_ok"].kind == "excluded"
    assert d["month"]["categoryNetCents"] == 1_000_000
    assert issue_kinds(d).count("excluded") == 6


def test_amazon_needs_grocery_tag_and_breakdown():
    d, dec = run(make_raw([
        spend(1, 1000, "groceries", merchant="Amazon"),
        spend(1, 700, "groceries", merchant="Amazon", tags=["grocery"]),
        spend(1, 300, "groceries", merchant="Whole Foods"),
        spend(1, 200, "groceries", merchant="合成小店"),
        spend(2, 500, "dining", diningChannel="delivery"),
        spend(2, 400, "dining"),
    ]))
    assert dec["t0"].category == "shopping"
    cats = {c["id"]: c for c in d["spending"]["categories"]}
    assert cats["groceries"]["breakdown"] == [
        {"label": "有杂货标识的 Amazon", "netCents": 700},
        {"label": "Whole Foods", "netCents": 300},
        {"label": "合成小店", "netCents": 200},
    ]
    assert cats["dining"]["breakdown"] == [{"label": "外卖", "netCents": 500}, {"label": "渠道待核实", "netCents": 400}]


def test_confirmed_spend_unknown_category_and_unclear_merchant():
    d, dec = run(make_raw([
        {"id": "ok", "postedOn": "2026-03-01", "amountCents": 800, "confirmedSpend": True, "channel": "card"},
        {"id": "unk", "postedOn": "2026-03-01", "amountCents": 600, "channel": "card"},
    ]))
    assert dec["ok"].category == "confirmed_uncategorized" and dec["unk"].kind == "review"
    assert d["spending"]["pieDenominatorCents"] == 800
    assert sorted((i["kind"], i["includedInSpending"]) for i in d["issues"]) == [("classification", False), ("classification", True)]


def test_pat_rules():
    raw = make_raw([
        spend(1, 1500, "dining", ownership="self_for_partner"),
        spend(1, 999, "subscriptions", ownership="partner", merchant="合成家人服务"),
        spend(1, 700, "shopping", ownership="unknown"),
    ], subscriptions=[{"name": "合成家人服务", "cadence": "monthly", "owner": "partner"}])
    d, dec = run(raw)
    assert dec["t0"].kind == "spend" and dec["t1"].kind == "ignored" and dec["t2"].kind == "review"
    assert d["month"]["categoryNetCents"] == 1500
    snap = snapshot_from_dict(raw)
    subs = build_subscriptions(LedgerView(snap, RULES, classify_all(snap, RULES)))
    assert subs["monthly"] == []


def test_non_usd_needs_conversion_basis():
    d, dec = run(make_raw([spend(1, 1000, currency="CAD")]))
    assert dec["t0"].kind == "review" and d["month"]["categoryNetCents"] == 0


def test_posted_without_date_listed_separately():
    d, dec = run(make_raw([{"amountCents": 1000, "category": "dining", "channel": "card"}]))
    assert dec["t0"].kind == "review" and d["issues"][0]["kind"] == "coverage"


# ---------- 余额 ----------

def test_card_overpayment_does_not_offset_other_card():
    raw = make_raw([], accounts=[
        {"id": "c1", "label": "卡一", "kind": "credit_card", "sourceBalanceCents": 30000},
        {"id": "c2", "label": "卡二", "kind": "credit_card", "sourceBalanceCents": -5000},
        {"id": "chk", "label": "支票", "kind": "cash", "sourceBalanceCents": 100000},
    ])
    d, _ = run(raw)
    assert d["outstandingCreditCardCents"] == 30000 and d["creditOverpaymentCents"] == 5000
    assert d["assetsCents"] == 105000 and d["liabilitiesCents"] == 30000 and d["netWorthCents"] == 75000


def test_missing_balance_is_partial_not_zero():
    raw = make_raw([], accounts=[
        {"id": "c1", "label": "卡一", "kind": "credit_card", "sourceBalanceCents": None},
        {"id": "chk", "label": "支票", "kind": "cash", "sourceBalanceCents": 100000},
    ])
    d, _ = run(raw)
    assert d["balanceCoverage"] == "partial"
    assert d["connections"][0]["accounts"][0]["positionCents"] is None
    assert "balance" in issue_kinds(d)


def test_comparable_net_worth_change_only_with_same_accounts():
    raw = make_raw([])
    raw["previousBalances"] = {"chk": 40000, "card": 0}
    d, _ = run(raw)
    assert d["comparableNetWorthChangeCents"] == 10000
    raw["previousBalances"] = {"chk": 40000}
    d, _ = run(raw)
    assert d["comparableNetWorthChangeCents"] is None


# ---------- 甜品茶饮零食、购物细分、近 7 日与本年分类汇总 ----------

def test_dessert_merchants_are_a_dining_breakdown():
    d, dec = run(make_raw([
        spend(1, 850, "dining", merchant="Mellow Mellow"),
        spend(1, 600, None, merchant="喜茶"),
        spend(2, 700, "dining", merchant="HEYTEA "),
        spend(2, 3000, "dining", merchant="合成餐厅", diningChannel="restaurant"),
        spend(3, 2500, "dining", merchant="合成外卖平台", diningChannel="delivery", tags=["mixed_order"]),
    ]))
    cats = {c["id"]: c for c in d["spending"]["categories"]}
    assert set(cats) == {"dining"} and cats["dining"]["netCents"] == 5150   # 甜品茶饮并入餐饮，不单独成类
    parts = {r["label"]: r["netCents"] for r in cats["dining"]["breakdown"]}
    assert parts == {"甜品茶饮": 2150, "餐厅": 3000}
    assert dec["t4"].kind == "review" and dec["t4"].issue.kind == "classification"  # 混合订单缺明细


def test_shopping_breakdown_by_channel_and_refund_inherits():
    d, _ = run(make_raw([
        spend(1, 3000, "shopping", merchant="Amazon"),
        spend(1, 2000, "groceries", merchant="Amazon"),                       # 无杂货标识 → 购物
        spend(2, 1500, "shopping", merchant="合成网店", purchaseChannel="online"),
        {"id": "store", "postedOn": "2026-03-02", "amountCents": 4000, "category": "shopping",
         "merchant": "合成百货", "channel": "card", "purchaseChannel": "in_store"},
        spend(3, 500, "shopping", merchant="合成小店"),
        {"id": "ref", "postedOn": "2026-03-04", "amountCents": -1000, "refundOf": "store", "channel": "card"},
    ]))
    shopping = next(c for c in d["spending"]["categories"] if c["id"] == "shopping")
    assert shopping["breakdown"] == [
        {"label": "Amazon 非杂货网购", "netCents": 5000},
        {"label": "线下购物", "netCents": 3000},
        {"label": "其他网购", "netCents": 1500},
        {"label": "渠道待核实", "netCents": 500},
    ]
    assert shopping["netCents"] == 10000


def test_category_periods_week_and_year():
    d, _ = run(make_raw([
        spend(1, 1000, "dining"),
        {"postedOn": "2026-01-15", "amountCents": 2000, "category": "groceries", "merchant": "Weee!", "channel": "card"},
        {"postedOn": "2026-02-27", "amountCents": 300, "category": "dining", "channel": "card"},   # 周外
        {"postedOn": "2026-02-28", "amountCents": 400, "category": "shopping", "channel": "card"},  # 周内
    ], coverage=("2026-01-01", None)))
    week, year = d["categoryPeriods"]["week"], d["categoryPeriods"]["year"]
    assert week["period"] == {"from": "2026-02-28", "through": "2026-03-06"} and week["coverage"] == "complete"
    assert {c["id"]: c["netCents"] for c in week["categories"]} == {"dining": 1000, "shopping": 400}
    assert sum(c["netCents"] for c in week["categories"]) == d["week"]["categoryNetCents"]
    assert year["period"] == {"from": "2026-01-01", "through": "2026-03-06"} and year["coverage"] == "complete"
    assert {c["id"]: c["netCents"] for c in year["categories"]} == {"groceries": 2000, "dining": 1300, "shopping": 400}
    assert year["pieDenominatorCents"] == 3700 and year["negativeCategoryNetCents"] == 0


def test_year_partial_and_unavailable_keep_gaps():
    d, _ = run(make_raw([spend(2, 1000, "dining")], coverage=("2026-02-15", None)))
    year = d["categoryPeriods"]["year"]
    assert year["coverage"] == "partial" and year["pieDenominatorCents"] == 1000   # 只含已知部分
    d, _ = run(make_raw([], coverage=("2026-04-01", "2026-04-30")))
    year = d["categoryPeriods"]["year"]
    assert year["coverage"] == "unavailable" and year["categories"] == [] and year["pieDenominatorCents"] is None


def test_delivery_platform_merchant_marks_delivery():
    d, _ = run(make_raw([
        spend(1, 2000, "dining", merchant="DoorDash"),
        spend(1, 1500, "dining", merchant="Uber Eats"),
        spend(2, 1000, "dining", merchant="合成餐厅"),
    ]))
    dining = next(c for c in d["spending"]["categories"] if c["id"] == "dining")
    assert dining["breakdown"] == [{"label": "外卖", "netCents": 3500}, {"label": "渠道待核实", "netCents": 1000}]
