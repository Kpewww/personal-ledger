"""网站对话：模型通过工具改规则（合成数据，模型响应为模拟）。"""
import json

import httpx
from fastapi.testclient import TestClient

from finance_api import assistant
from finance_api.ai_labels import rules_for_user
from finance_api.api.app import create_app
from finance_api.config import DEMO_USER_ID, Settings
from finance_api.db.session import migrate
from finance_api.ledger.engine import build_dashboard
from finance_api.ledger.model import snapshot_from_dict
from finance_api.ledger.rules import Rules
from finance_api.store import ensure_user, publish_snapshot

from conftest import demo_raw, make_raw


def fake_openai(sink):
    """第一轮返回两个工具调用，第二轮返回文字回答。"""
    def handler(request):
        body = json.loads(request.content)
        sink.append(body)
        if len(sink) == 1:
            return httpx.Response(200, json={"status": "completed", "output": [
                {"type": "reasoning", "id": "rs1", "summary": [], "encrypted_content": "x"},
                {"type": "function_call", "call_id": "c1", "name": "set_payee_category",
                 "arguments": json.dumps({"payee": "Syn Friend", "category": "gifts"})},
                {"type": "function_call", "call_id": "c2", "name": "set_merchant_category",
                 "arguments": json.dumps({"merchant": "SYN NOODLE HOUSE 1234", "category": "dining", "dining_channel": "restaurant"})},
            ]})
        return httpx.Response(200, json={"status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "好的，已经改好了。"}]}]})
    return httpx.MockTransport(handler)


def make_app(tmp_path, **kw):
    url = f"sqlite:///{tmp_path / 'a.sqlite'}"
    migrate(url)
    s = Settings(database_url=url, demo_mode=True, serverless=True, openai_api_key="test-key",
                 openai_base_url="https://openai.example.test/v1", **kw)
    app = create_app(s)
    with app.state.Session() as db:
        ensure_user(db, DEMO_USER_ID, "test")
        publish_snapshot(db, DEMO_USER_ID, snapshot_from_dict(demo_raw()), Rules())
        db.commit()
    return app, s


def test_chat_applies_tool_calls_and_rules_change(tmp_path, monkeypatch):
    sink = []
    monkeypatch.setattr(assistant, "TRANSPORT", fake_openai(sink))
    app, s = make_app(tmp_path)
    c = TestClient(app)
    r = c.post("/api/v1/assistant/messages", headers={"Idempotency-Key": "k1"},
               json={"messages": [{"role": "user", "content": "转给 Syn Friend 的 Zelle 是赠予，Syn Noodle 是餐厅"}]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["reply"] == "好的，已经改好了。"
    assert [a["kind"] for a in out["actions"]] == ["payee_category", "merchant_category"]
    first, second = sink
    assert first["tools"] == assistant.TOOLS and first["store"] is False
    assert "待核实事项" in first["instructions"] and "赠予" in first["instructions"]
    head, issues = first["instructions"].split("待核实事项（")
    assert "合成待入账 $8.00" in head and "合成待入账" not in issues        # 待入账单列，不算待核实
    assert "账户余额" in head and "今天（美西时间）" in head and "示例月付会员" in head
    outputs = [i for i in second["input"] if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert [o["call_id"] for o in outputs] == ["c1", "c2"]
    assert any(i.get("type") == "reasoning" for i in second["input"] if isinstance(i, dict))   # 推理内容原样带回
    with app.state.Session() as db:
        rules = rules_for_user(db, DEMO_USER_ID, s)
    assert rules.payee_category("SYN FRIEND") == ("Syn Friend", "gifts")
    assert rules.merchant_labels["syn noodle house"][:2] == ("dining", "restaurant")
    raw = make_raw([{"id": "z", "postedOn": "2026-03-03", "amountCents": 5000, "channel": "zelle",
                     "counterparty": "SYN FRIEND", "accountId": "chk"},
                    {"id": "n", "postedOn": "2026-03-04", "amountCents": 1800, "merchant": "Syn Noodle House",
                     "description": "SYN NOODLE HOUSE 1234", "channel": "card", "category": "transport"}])
    _, view = build_dashboard(snapshot_from_dict(raw), rules)
    dec = {d.tx_id: d for d in view.decisions}
    assert (dec["z"].kind, dec["z"].category) == ("spend", "gifts")
    assert (dec["n"].category, dec["n"].reason) == ("dining", "本人确认的商户类别")   # 本人确认覆盖银行类别


def test_chat_validates_budget_and_missing_key(tmp_path, monkeypatch):
    app, s = make_app(tmp_path, ai_daily_chat=1)
    c = TestClient(app)
    msg = {"messages": [{"role": "user", "content": "你好"}]}
    assert c.post("/api/v1/assistant/messages", headers={"Idempotency-Key": "a"},
                  json={"messages": [{"role": "assistant", "content": "x"}]}).status_code == 400
    monkeypatch.setattr(assistant, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(200, json={
        "status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "您好"}]}]})))
    ok = c.post("/api/v1/assistant/messages", headers={"Idempotency-Key": "b"}, json=msg)
    assert ok.status_code == 200 and ok.json()["actions"] == []
    assert c.post("/api/v1/assistant/messages", headers={"Idempotency-Key": "c"}, json=msg).status_code == 429


def test_chat_without_model_is_unavailable(tmp_path):
    (tmp_path / "n").mkdir()
    url = f"sqlite:///{tmp_path / 'n' / 'n.sqlite'}"
    migrate(url)
    app = create_app(Settings(database_url=url, demo_mode=True, serverless=True))
    with app.state.Session() as db:
        ensure_user(db, DEMO_USER_ID, "test")
        publish_snapshot(db, DEMO_USER_ID, snapshot_from_dict(demo_raw()), Rules())
        db.commit()
    r = TestClient(app).post("/api/v1/assistant/messages", headers={"Idempotency-Key": "a"},
                             json={"messages": [{"role": "user", "content": "你好"}]})
    assert r.status_code == 503 and r.json()["code"] == "AI_UNAVAILABLE"


def test_search_and_month_tools_read_the_ledger(tmp_path):
    raw = make_raw([
        {"id": "w1", "postedOn": "2026-03-02", "amountCents": 2304, "merchant": "Whole Foods Market",
         "description": "WHOLEFDS SNV 10234", "channel": "card", "category": "groceries"},
        {"id": "w2", "postedOn": "2026-02-20", "amountCents": 599, "merchant": "Whole Foods Market",
         "description": "WHOLEFDS SNV 10234", "channel": "card", "category": "groceries"},
        {"id": "x", "postedOn": "2026-03-03", "amountCents": 1200, "merchant": "Syn Cafe", "channel": "card",
         "category": "dining"},
    ])
    _, view = build_dashboard(snapshot_from_dict(raw), Rules())
    lookup = assistant.LedgerLookup(None, "u", Settings(), None, {})
    lookup._view = view
    found = lookup.search({"text": "whole foods", "from_date": "2026-01-01", "to_date": None, "status": "any", "limit": 10})
    assert found["count"] == 2 and [t["date"] for t in found["transactions"]] == ["2026-03-02", "2026-02-20"]
    first = found["transactions"][0]
    assert first["amount"] == "$23.04" and first["how"] == "计入消费" and first["category"] == "杂货"
    assert "10234" not in json.dumps(found)                                  # 参考号、门店号不发
    month = lookup.month("2026-02")
    assert month["ok"] and month["largest"][0]["amount"] == "$5.99"
    assert lookup.search({"text": None, "from_date": "bad", "to_date": None, "status": "any", "limit": 5})["ok"] is False


def test_confirming_a_deli_hint_with_a_short_name_clears_it():
    raw = make_raw([
        {"id": f"w{i}", "postedOn": f"2026-03-0{i}", "amountCents": 1200, "merchant": "Whole Foods Market",
         "description": "WHOLEFDS SNV 10234", "channel": "card", "category": "groceries"} for i in (2, 3)])
    before, _ = build_dashboard(snapshot_from_dict(raw), Rules())
    assert any("熟食" in i["text"] for i in before["issues"])
    confirmed = Rules(merchant_labels={"whole foods": ("groceries", None, 1.0, "本人在对话里确认", "user")})
    after, view = build_dashboard(snapshot_from_dict(raw), confirmed)
    assert not any("熟食" in i["text"] for i in after["issues"])             # 本人说算杂货：提示消失
    assert {d.category for d in view.decisions} == {"groceries"}
    # AI 标签不允许短名匹配，只有本人确认的才行
    ai = Rules(merchant_labels={"whole foods": ("dining", "restaurant", 0.99, None, "ai")})
    assert ai.label_for("Whole Foods Market") is None


def test_prompt_requires_tools_before_claiming_changes():
    text = assistant.build_instructions({}, {}, "先生", "2026-03-07")
    assert "只有工具返回 ok 才能说" in text and "set_merchant_category(商户, groceries)" in text
