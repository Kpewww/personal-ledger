"""规则识别不出的商户交给模型联网判断：把握 ≥ 70% 归入，否则请本人决定。全部为合成商户，模型响应为模拟。"""
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from finance_api import ai_labels
from finance_api.config import Settings
from finance_api.crypto import generate_key
from finance_api.db.models import MerchantLabel
from finance_api.db.session import migrate
from finance_api.ledger.engine import build_dashboard
from finance_api.ledger.model import snapshot_from_dict
from finance_api.ledger.rules import Rules

from conftest import make_raw
from fake_plaid import FakePlaid, ptx
from test_plaid_service import NOW, USER, dashboard, link, sync

UNKNOWN = "ZZZ_UNMAPPED"   # 映射不到类别


def raw_with(*txs):
    raw = make_raw([], cutoff="2026-03-06")
    raw["transactions"] = [
        {"id": tid, "accountId": "card", "status": "posted", "amountCents": cents, "postedOn": day,
         "merchant": merchant, "description": f"{merchant.upper()} #4471 REF9x8y7z", "channel": "card",
         "tags": ["pfc:GENERAL_SERVICES_OTHER"]}
        for tid, cents, day, merchant in txs]
    return raw


def decisions(raw, rules):
    _, view = build_dashboard(snapshot_from_dict(raw), rules)
    return {d.tx_id: d for d in view.decisions}


def test_labels_apply_by_confidence():
    raw = raw_with(("a", 1800, "2026-03-02", "Syn Ramen Bar"), ("b", 4200, "2026-03-03", "Syn Mystery Co"),
                   ("c", 900, "2026-03-04", "Syn Boba Lab"))
    rules = Rules(merchant_labels={
        "syn ramen bar": ("dining", "restaurant", 0.92, "搜索显示是拉面店", "ai"),
        "syn mystery co": ("shopping", None, 0.55, "信息很少", "ai"),
        "syn boba lab": ("dining", "treats", 0.4, None, "user"),   # 本人确认的不看把握
    })
    dec = decisions(raw, rules)
    assert (dec["a"].kind, dec["a"].category, dec["a"].breakdown) == ("spend", "dining", "餐厅")
    assert "把握 92%" in dec["a"].reason and "拉面店" in dec["a"].reason
    assert dec["b"].kind == "review" and "模型猜测是购物（把握 55%" in dec["b"].issue.text and "请您决定" in dec["b"].issue.text
    assert (dec["c"].kind, dec["c"].category, dec["c"].reason) == ("spend", "dining", "本人确认的商户类别")
    # 标签变化会改变规则指纹（看板要重新发布）
    assert Rules().fingerprint() != rules.fingerprint()


def model_reply(items, status=200, sink=None, reject_tools=False):
    def handler(request):
        body = json.loads(request.content)
        if sink is not None:
            sink.append(body)
        if reject_tools and "tools" in body:
            return httpx.Response(400, json={"error": {"message": "tool not available"}})
        text = json.dumps({"items": items}, ensure_ascii=False)
        return httpx.Response(status, json={"status": "completed", "output": [
            {"type": "web_search_call", "status": "completed"},
            {"type": "message", "content": [{"type": "output_text", "text": "```json\n" + text + "\n```"}]}]})
    return httpx.MockTransport(handler)


@pytest.fixture
def db(tmp_path):
    from finance_api.db.session import make_engine, make_sessionmaker
    url = f"sqlite:///{tmp_path / 'l.sqlite'}"
    migrate(url)
    with make_sessionmaker(make_engine(url))() as session:
        yield session


SETTINGS = Settings(openai_api_key="test-key", openai_base_url="https://openai.example.test/v1")


def test_label_unknown_merchants_stores_results_and_sends_no_identifiers(db, monkeypatch):
    sink = []
    monkeypatch.setattr(ai_labels, "TRANSPORT", model_reply([
        {"id": "m1", "category": "dining", "diningChannel": "restaurant", "confidence": 0.9, "evidence": "拉面店"},
        {"id": "m2", "category": "not-a-category", "confidence": 0.99},
    ], sink=sink))
    raw = raw_with(("a", 1800, "2026-03-02", "Syn Ramen Bar"), ("b", 4200, "2026-03-03", "Syn Mystery Co"),
                   ("a2", 2100, "2026-03-05", "Syn Ramen Bar"))
    snap = snapshot_from_dict(raw)
    assert ai_labels.label_unknown_merchants(db, USER, SETTINGS, snap, Rules(), 30, now=NOW) == 1
    body = sink[0]
    assert body["tools"] == [{"type": "web_search"}] and body["store"] is False
    sent = body["input"][0]["content"]
    assert "Syn Ramen Bar" in sent and sent.count("Syn Ramen Bar") == 1   # 同一商户只问一次
    for secret in ("4471", "REF9x8y7z", "card", '"a"', "a2"):           # 门店号、参考号、账户、交易 ID 不发
        assert secret not in sent
    labels = ai_labels.load_labels(db, USER)
    assert labels["syn ramen bar"][:3] == ("dining", "restaurant", 0.9)
    assert labels["syn mystery co"][0] is None                            # 无效类别不采用
    dec = decisions(raw, ai_labels.rules_for_user(db, USER, SETTINGS))
    assert dec["a"].category == "dining" and dec["a2"].category == "dining" and dec["b"].kind == "review"
    # 已问过的不再问；没给出类别的一天后再试
    sink.clear()
    assert ai_labels.label_unknown_merchants(db, USER, SETTINGS, snap, Rules(), 30, now=NOW + timedelta(hours=2)) == 0
    assert sink == []
    ai_labels.label_unknown_merchants(db, USER, SETTINGS, snap, Rules(), 30, now=NOW + timedelta(days=2))
    assert len(sink) == 1 and "Syn Mystery Co" in sink[0]["input"][0]["content"] and "Ramen" not in sink[0]["input"][0]["content"]


def test_failures_are_recorded_and_search_rejection_falls_back(db, monkeypatch):
    snap = snapshot_from_dict(raw_with(("a", 1800, "2026-03-02", "Syn Ramen Bar")))
    monkeypatch.setattr(ai_labels, "TRANSPORT", model_reply([], status=500))
    assert ai_labels.label_unknown_merchants(db, USER, SETTINGS, snap, Rules(), 30, now=NOW) == 0
    row = db.get(MerchantLabel, (USER, "syn ramen bar"))
    assert row.category is None and row.evidence == "调用失败"
    sink = []
    monkeypatch.setattr(ai_labels, "TRANSPORT", model_reply(
        [{"id": "m1", "category": "dining", "diningChannel": "restaurant", "confidence": 0.8}], sink=sink, reject_tools=True))
    assert ai_labels.label_unknown_merchants(db, USER, SETTINGS, snap, Rules(), 30, now=NOW + timedelta(days=2)) == 1
    assert "tools" in sink[0] and "tools" not in sink[1]
    # 没有 key、关掉开关或时间不够都不调用
    for s, secs in ((replace(SETTINGS, openai_api_key=None), 30), (replace(SETTINGS, ai_classify_enabled=False), 30),
                    (SETTINGS, 5)):
        assert ai_labels.label_unknown_merchants(db, USER, s, snap, Rules(), secs, now=NOW + timedelta(days=9)) == 0


def test_sync_labels_unknown_merchant_before_publishing(tmp_path, monkeypatch):
    from finance_api.api.app import create_app
    url = f"sqlite:///{tmp_path / 'p.sqlite'}"
    migrate(url)
    settings = Settings(database_url=url, plaid_client_id="client-id-synthetic", plaid_secret="proxy-injected",
                        token_encryption_key=generate_key(), cookie_secure=False,
                        openai_api_key="test-key", openai_base_url="https://openai.example.test/v1")
    app = create_app(settings)
    fake = FakePlaid()
    fake.update_status = "HISTORICAL_UPDATE_COMPLETE"
    app.state.plaid_client = fake.client()
    monkeypatch.setattr(ai_labels, "TRANSPORT", model_reply(
        [{"id": "m1", "category": "fitness", "diningChannel": None, "confidence": 0.85, "evidence": "攀岩馆"}]))
    fake.push(added=[ptx("t1", 30.00, "2026-03-02", detailed=UNKNOWN, name="Syn Climb Gym")])
    conn_id = link(app, settings, fake)
    status, _ = sync(app, settings, conn_id)
    assert status == "updated"
    d = dashboard(app)
    assert any(c["id"] == "fitness" and c["netCents"] == 3000 for c in d["spending"]["categories"])
    assert not [i for i in d["issues"] if i["kind"] == "classification"]


def test_confident_label_overrides_a_wrong_bank_category_but_not_user_rules():
    raw = raw_with(("a", 4_500, "2026-03-02", "Syn Dragon Hall"))
    raw["transactions"][0]["category"] = "groceries"          # 银行（Plaid）给错的类别
    sure = Rules(merchant_labels={"syn dragon hall": ("dining", "restaurant", 0.9, "搜索显示是中餐馆", "ai")})
    d = decisions(raw, sure)["a"]
    assert (d.category, d.breakdown) == ("dining", "餐厅") and "覆盖了银行给的杂货" in d.reason
    unsure = Rules(merchant_labels={"syn dragon hall": ("dining", "restaurant", 0.8, None, "ai")})
    assert decisions(raw, unsure)["a"].category == "groceries"   # 把握不到 85% 不推翻
    from finance_api.ledger.rules import parse_merchant_rules
    mine = Rules(merchant_labels=sure.merchant_labels, merchant_rules=parse_merchant_rules("SYN DRAGON=shopping"))
    assert decisions(raw, mine)["a"].category == "shopping"     # 本人规则优先


def test_candidates_include_spends_to_double_check_bank_categories():
    raw = raw_with(("a", 4_500, "2026-03-02", "Syn Dragon Hall"))
    raw["transactions"][0]["category"] = "groceries"
    items = ai_labels.candidates(snapshot_from_dict(raw), Rules(), {}, NOW, 12)
    assert [i["key"] for i in items] == ["syn dragon hall"]


def test_daily_cap_limits_merchants_asked(db, monkeypatch):
    """每天（PT）最多联网识别 ai_daily_classify 个商户；用完当天不再调用，第二天恢复。"""
    from finance_api import ai_budget
    sink = []
    monkeypatch.setattr(ai_labels, "TRANSPORT", model_reply([
        {"id": "m1", "category": "shopping", "confidence": 0.9}, {"id": "m2", "category": "shopping", "confidence": 0.9}],
        sink=sink))
    capped = replace(SETTINGS, ai_daily_classify=2)
    raw = raw_with(("a", 3000, "2026-03-02", "Syn One"), ("b", 2000, "2026-03-03", "Syn Two"),
                   ("c", 1000, "2026-03-04", "Syn Three"))
    snap = snapshot_from_dict(raw)
    ai_labels.label_unknown_merchants(db, USER, capped, snap, Rules(), 30, now=NOW)
    sent = sink[0]["input"][0]["content"]
    assert "Syn One" in sent and "Syn Two" in sent and "Syn Three" not in sent   # 金额大的先问，只问 2 个
    assert ai_budget.used_today(db, USER, "classify", NOW) == 2
    sink.clear()
    ai_labels.label_unknown_merchants(db, USER, capped, snap, Rules(), 30, now=NOW + timedelta(hours=1))
    assert sink == []                                                            # 当天额度用完
    ai_labels.label_unknown_merchants(db, USER, capped, snap, Rules(), 30, now=NOW + timedelta(days=1))
    assert len(sink) == 1 and "Syn Three" in sink[0]["input"][0]["content"]       # 第二天恢复
    assert ai_labels.label_unknown_merchants(db, USER, replace(SETTINGS, ai_daily_classify=0), snap, Rules(), 30,
                                             now=NOW + timedelta(days=5)) == 0    # 上限 0 = 不用模型


def test_daily_limits_from_env(monkeypatch):
    monkeypatch.setenv("AI_DAILY_CLASSIFY", "15")
    monkeypatch.setenv("AI_DAILY_RECEIPT", "bad")
    monkeypatch.setenv("AI_DAILY_REPORT", "0")
    s = Settings.from_env()
    assert (s.ai_daily_classify, s.ai_daily_receipt, s.ai_daily_report) == (15, 30, 0)


def test_directory_and_multi_use_merchants_are_not_sent_to_the_model(db, monkeypatch):
    from finance_api.ledger.rules import rules_from_settings
    sink = []
    monkeypatch.setattr(ai_labels, "TRANSPORT", model_reply([], sink=sink))
    raw = raw_with(("a", 900, "2026-03-02", "Starbucks"), ("b", 5000, "2026-03-03", "Costco Wholesale"),
                   ("c", 1200, "2026-03-04", "Syn Unknown Bistro"))
    rules = rules_from_settings(SETTINGS)
    ai_labels.label_unknown_merchants(db, USER, SETTINGS, snapshot_from_dict(raw), rules, 30, now=NOW)
    sent = sink[0]["input"][0]["content"]
    assert "Syn Unknown Bistro" in sent and "Starbucks" not in sent and "Costco" not in sent


def test_labels_are_not_shared_between_users_by_default(db, monkeypatch):
    db.add(MerchantLabel(user_id="pat", merchant_key="syn ramen bar", category="dining", dining_channel="restaurant",
                         confidence=0.9, evidence="拉面店", source="ai", model="m", updated_at=NOW))
    db.flush()
    assert "syn ramen bar" not in ai_labels.load_labels(db, USER)                     # 默认各算各的
    sink = []
    monkeypatch.setattr(ai_labels, "TRANSPORT", model_reply([], sink=sink))
    raw = raw_with(("a", 1800, "2026-03-02", "Syn Ramen Bar"))
    ai_labels.label_unknown_merchants(db, USER, SETTINGS, snapshot_from_dict(raw), Rules(), 30, now=NOW)
    assert len(sink) == 1 and "Syn Ramen Bar" in sink[0]["input"][0]["content"]      # 自己问一次，不借别人的


def test_labels_found_by_one_user_are_reused_by_the_other_when_enabled(db, monkeypatch):
    shared = replace(SETTINGS, ai_share_labels=True)
    db.add(MerchantLabel(user_id="pat", merchant_key="syn ramen bar", category="dining", dining_channel="restaurant",
                         confidence=0.9, evidence="拉面店", source="ai", model="m", updated_at=NOW))
    db.add(MerchantLabel(user_id="pat", merchant_key="syn private", category="shopping", confidence=1.0,
                         source="user", model=None, updated_at=NOW))
    db.flush()
    labels = ai_labels.load_labels(db, USER, share=True)
    assert labels["syn ramen bar"][0] == "dining" and "syn private" not in labels   # 本人确认的不借
    assert ai_labels.rules_for_user(db, USER, shared).merchant_labels["syn ramen bar"][0] == "dining"
    sink = []
    monkeypatch.setattr(ai_labels, "TRANSPORT", model_reply([], sink=sink))
    raw = raw_with(("a", 1800, "2026-03-02", "Syn Ramen Bar"))
    ai_labels.label_unknown_merchants(db, USER, shared, snapshot_from_dict(raw), Rules(), 30, now=NOW)
    assert sink == []                                                                # 已识别过，不再问
