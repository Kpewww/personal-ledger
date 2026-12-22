"""订单邮件证据：解析、鉴权、幂等，以及按商品把银行那一笔拆到各类别（合计不变）。全部为合成数据。"""
import json
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

from finance_api import evidence
from finance_api.api.app import create_app
from finance_api.config import Settings
from finance_api.db.session import migrate
from finance_api.ledger.checks import verify
from finance_api.ledger.engine import build_dashboard
from finance_api.ledger.model import snapshot_from_dict
from finance_api.ledger.rules import Evidence, Rules
from finance_api.store import ensure_user, publish_snapshot

from conftest import make_raw

TOKEN = "synthetic-evidence-token-0123456789"


def raw_with(*txs):
    raw = make_raw([], cutoff="2026-03-06")
    raw["transactions"] = [{"id": tid, "accountId": "card", "status": "posted", "amountCents": cents, "postedOn": day,
                            "merchant": merchant, "category": cat, "channel": "card", "purchaseChannel": "online"}
                           for tid, cents, day, merchant, cat in txs]
    return raw


ORDER = Evidence("m1", "Amazon", date(2026, 3, 1), 5_427, (
    {"name": "合成牛奶", "amountCents": 1_000, "category": "groceries", "confidence": 0.95},
    {"name": "合成鸡蛋", "amountCents": 1_000, "category": "groceries", "confidence": 0.9},
    {"name": "合成数据线", "amountCents": 3_000, "category": "shopping", "confidence": 0.9},
))


def test_amazon_order_is_split_by_item_and_totals_still_reconcile():
    raw = raw_with(("a", 5_427, "2026-03-03", "Amazon.com", "shopping"), ("b", 2_000, "2026-03-04", "合成店", "dining"))
    dashboard, view = build_dashboard(snapshot_from_dict(raw), Rules(evidence=(ORDER,)))
    d = {x.tx_id: x for x in view.decisions}["a"]
    assert [(c, a) for c, _, a, _ in d.parts()] == [("shopping", 3_257), ("groceries", 2_170)]   # 税按比例分摊
    assert sum(a for _, _, a, _ in d.parts()) == 5_427 and "按订单邮件拆分" in d.reason
    cats = {c["id"]: c["netCents"] for c in dashboard["spending"]["categories"]}
    assert cats["groceries"] == 2_170 and cats["shopping"] == 3_257
    assert dashboard["month"]["categoryNetCents"] == 5_427 + 2_000
    verify(dashboard, view)   # 核账照样通过
    day = next(x for x in dashboard["spending"]["dayItems"] if x["date"] == "2026-03-03")
    assert any("合成牛奶" in i["merchant"] and i["categoryId"] == "groceries" for i in day["items"])


def test_no_split_when_ambiguous_or_mismatched():
    twin = raw_with(("a", 5_427, "2026-03-03", "Amazon.com", "shopping"), ("b", 5_427, "2026-03-04", "Amazon.com", "shopping"))
    _, view = build_dashboard(snapshot_from_dict(twin), Rules(evidence=(ORDER,)))
    assert all(not x.splits for x in view.decisions)          # 同额两笔：不知道是哪笔，不拆
    far = raw_with(("a", 5_427, "2026-02-01", "Amazon.com", "shopping"))
    _, view = build_dashboard(snapshot_from_dict(far), Rules(evidence=(ORDER,)))
    assert not view.decisions[0].splits                         # 日期差太远
    other = raw_with(("a", 5_427, "2026-03-03", "Weee!", "groceries"))
    _, view = build_dashboard(snapshot_from_dict(other), Rules(evidence=(ORDER,)))
    assert not view.decisions[0].splits                         # 商户不同


def test_low_confidence_items_stay_in_original_category():
    unsure = Evidence("m2", "Amazon", date(2026, 3, 1), 4_000, (
        {"name": "合成零食", "amountCents": 1_000, "category": "groceries", "confidence": 0.9},
        {"name": "合成不明物", "amountCents": 3_000, "category": "health", "confidence": 0.3},
    ))
    _, view = build_dashboard(snapshot_from_dict(raw_with(("a", 4_000, "2026-03-03", "Amazon.com", "shopping"))),
                              Rules(evidence=(unsure,)))
    assert [(c, a) for c, _, a, _ in view.decisions[0].parts()] == [("shopping", 3_000), ("groceries", 1_000)]


def openai_reply(payload, sink=None):
    def handler(request):
        if sink is not None:
            sink.append(json.loads(request.content))
        text = json.dumps(payload, ensure_ascii=False)
        return httpx.Response(200, json={"status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": text}]}]})
    return httpx.MockTransport(handler)


@pytest.fixture
def app(tmp_path):
    url = f"sqlite:///{tmp_path / 'e.sqlite'}"
    migrate(url)
    s = Settings(database_url=url, openai_api_key="test-key", openai_base_url="https://openai.example.test/v1",
                 evidence_tokens=((TOKEN, "owner"),))
    application = create_app(s)
    with application.state.Session() as db:
        ensure_user(db, "owner", "owner")
        raw = raw_with(("a", 5_427, "2026-03-03", "Amazon.com", "shopping"))
        raw["version"] = "test-owner"
        publish_snapshot(db, "owner", snapshot_from_dict(raw), Rules())
        db.commit()
    return application


def test_endpoint_requires_token_parses_once_and_keeps_no_raw_text(app, monkeypatch):
    sink = []
    monkeypatch.setattr(evidence, "TRANSPORT", openai_reply({
        "isOrder": True, "merchant": "Amazon", "orderId": "SYN-1", "orderDate": "2026-03-01", "totalCents": 5427,
        "items": [{"name": "合成牛奶", "amountCents": 1000, "category": "groceries", "confidence": 0.95},
                  {"name": "合成数据线", "amountCents": 3000, "category": "shopping", "confidence": 0.9},
                  {"name": "坏数据", "amountCents": -5, "category": "groceries", "confidence": 1}]}, sink))
    c = TestClient(app)
    body = {"messageId": "msg-1", "from": "orders@example.test", "subject": "Your order", "text": "合成订单正文 SECRET-LINE"}
    assert c.post("/internal/evidence/emails", json=body).status_code == 401
    assert c.post("/internal/evidence/emails", json=body, headers={"Authorization": "Bearer wrong-token-xxxxxxxxxxxxxxxx"}).status_code == 401
    ok = c.post("/internal/evidence/emails", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 200 and ok.json() == {"status": "parsed", "items": 2}
    again = c.post("/internal/evidence/emails", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
    assert again.json()["duplicate"] is True and len(sink) == 1          # 同一封只解析一次
    from finance_api.db.models import EmailEvidence
    with app.state.Session() as db:
        row = db.get(EmailEvidence, ("owner", "msg-1"))
        assert "SECRET-LINE" not in json.dumps(row.items, ensure_ascii=False)   # 原文不落库
        assert row.total_cents == 5427 and len(row.items) == 2




def test_email_without_body_is_accepted_once_without_calling_model(app, monkeypatch):
    sink = []
    monkeypatch.setattr(evidence, "TRANSPORT", openai_reply({"isOrder": False}, sink))
    c = TestClient(app)
    body = {"messageId": "img-only", "from": "shop@example.test", "subject": "Your order", "text": "  "}
    first = c.post("/internal/evidence/emails", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
    assert first.status_code == 200 and first.json()["status"] == "not_order"   # 2xx：脚本记为已推送，不再每小时重推
    again = c.post("/internal/evidence/emails", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
    assert again.json()["duplicate"] is True and sink == []                     # 不调用模型
def test_evidence_tokens_parsed_from_env(monkeypatch):
    monkeypatch.setenv("EVIDENCE_TOKENS", f"{TOKEN}:owner;short:pat")
    assert Settings.from_env().evidence_tokens == ((TOKEN, "owner"),)    # 太短的令牌不认


def test_template_matches_the_script_in_tools():
    from pathlib import Path
    from finance_api.evidence_script import SCRIPT_TEMPLATE
    assert SCRIPT_TEMPLATE == (Path(__file__).resolve().parents[3] / "tools/gmail-apps-script/Code.gs").read_text()


def test_self_service_tokens_per_user(tmp_path, monkeypatch):
    from finance_api.api.auth import COOKIE_NAME, issue_session
    from finance_api.db.models import AuditLog, EmailEvidence
    from sqlalchemy import select
    url = f"sqlite:///{tmp_path / 't.sqlite'}"
    migrate(url)
    s = Settings(database_url=url, app_env="production", owner_user_id="owner", cookie_secure=False,
                 login_accounts=(("me", "pw-1", "owner"), ("pat", "pw-2", "pat")), openai_api_key="test-key",
                 openai_base_url="https://openai.example.test/v1",
                 plaid_webhook_url="https://api.example.test/webhooks/plaid")
    app = create_app(s)
    with app.state.Session() as db:
        for uid in ("owner", "pat"):
            ensure_user(db, uid, "owner")
        cookies = {uid: {COOKIE_NAME: issue_session(db, uid, 1)} for uid in ("owner", "pat")}
        db.commit()
    c = TestClient(app)
    assert c.get("/api/v1/evidence/token", cookies=cookies["pat"]).json()["configured"] is False
    issued = c.post("/api/v1/evidence/token", json={}, headers={"Idempotency-Key": "k1"}, cookies=cookies["pat"])
    assert issued.status_code == 201
    body = issued.json()
    assert body["endpoint"] == "https://api.example.test/internal/evidence/emails"
    assert f"var TOKEN = '{body['token']}';" in body["script"] and f"var API_URL = '{body['endpoint']}';" in body["script"]
    assert c.post("/api/v1/evidence/token", json={"x": 1}, headers={"Idempotency-Key": "k2"},
                  cookies=cookies["pat"]).status_code == 400
    monkeypatch.setattr(evidence, "TRANSPORT", openai_reply({"isOrder": False}))
    push = {"messageId": "acct:1", "from": "x@example.test", "subject": "s", "text": "t"}
    r = c.post("/internal/evidence/emails", json=push, headers={"Authorization": f"Bearer {body['token']}"})
    assert r.status_code == 200
    with app.state.Session() as db:
        assert db.get(EmailEvidence, ("pat", "acct:1")) is not None        # 进的是 Pat 的账本
        assert db.get(EmailEvidence, ("owner", "acct:1")) is None
        assert body["token"] not in str([a.detail for a in db.scalars(select(AuditLog))])
    status = c.get("/api/v1/evidence/token", cookies=cookies["pat"]).json()
    assert status["configured"] and status["lastUsedAt"] and status["emails"]["notOrder"] == 1
    assert c.get("/api/v1/evidence/token", cookies=cookies["owner"]).json()["configured"] is False
    # 重新生成后旧令牌失效；停用后新令牌也失效
    again = c.post("/api/v1/evidence/token", json={}, headers={"Idempotency-Key": "k3"}, cookies=cookies["pat"]).json()
    assert c.post("/internal/evidence/emails", json={**push, "messageId": "acct:2"},
                  headers={"Authorization": f"Bearer {body['token']}"}).status_code == 401
    assert c.delete("/api/v1/evidence/token", cookies=cookies["pat"]).status_code == 204
    assert c.post("/internal/evidence/emails", json={**push, "messageId": "acct:3"},
                  headers={"Authorization": f"Bearer {again['token']}"}).status_code == 401


def test_receipt_daily_cap_returns_429_without_calling_model(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'cap.sqlite'}"
    migrate(url)
    s = Settings(database_url=url, openai_api_key="test-key", openai_base_url="https://openai.example.test/v1",
                 evidence_tokens=((TOKEN, "owner"),), ai_daily_receipt=1)
    application = create_app(s)
    sink = []
    monkeypatch.setattr(evidence, "TRANSPORT", openai_reply({"isOrder": False}, sink))
    c = TestClient(application)
    auth = {"Authorization": f"Bearer {TOKEN}"}
    first = c.post("/internal/evidence/emails", json={"messageId": "m-1", "text": "合成邮件"}, headers=auth)
    assert first.status_code == 200 and len(sink) == 1
    second = c.post("/internal/evidence/emails", json={"messageId": "m-2", "text": "合成邮件"}, headers=auth)
    assert second.status_code == 429 and len(sink) == 1          # 没调模型，脚本下次再推
    dup = c.post("/internal/evidence/emails", json={"messageId": "m-1", "text": "合成邮件"}, headers=auth)
    assert dup.status_code == 200 and dup.json()["duplicate"] is True   # 已解析过的不受影响


def test_whole_foods_bank_descriptor_matches_receipt_merchant():
    from finance_api.ledger.classify import _family
    assert _family("WHOLEFDS SNV 10234") == _family("Whole Foods Market") == "whole"


def test_order_emails_only_mark_pending_and_are_merged_on_the_next_read(app, monkeypatch):
    """每封邮件都重算看板太费数据库流量：只记“待重算”，下次读看板（或每日定时任务）合并重算一次。"""
    from finance_api import plaid_service
    from finance_api.api.auth import COOKIE_NAME, issue_session
    from finance_api.db.models import LedgerVersion, UserSetting
    monkeypatch.setattr(evidence, "TRANSPORT", openai_reply({
        "isOrder": True, "merchant": "Amazon", "orderId": "SYN-2", "orderDate": "2026-03-01", "totalCents": 5427,
        "items": [{"name": "合成牛奶", "amountCents": 1000, "category": "groceries", "confidence": 0.95}]}, []))
    calls = []
    monkeypatch.setattr(plaid_service, "publish_connected", lambda db, user_id, *a, **k: calls.append(user_id) or (None, False))
    with app.state.Session() as db:
        from finance_api.ledger.rules import RULES_VERSION
        row = db.get(LedgerVersion, "test-owner")
        row.source_mode, row.rules_version = "connected", RULES_VERSION     # 当作已连银行、规则最新的账本
        cookie = {COOKIE_NAME: issue_session(db, "owner", 1)}
        db.commit()
    c = TestClient(app)
    for i in range(3):
        body = {"messageId": f"msg-{i}", "from": "orders@example.test", "subject": "Your order", "text": "合成订单"}
        assert c.post("/internal/evidence/emails", json=body, headers={"Authorization": f"Bearer {TOKEN}"}).json()["status"] == "parsed"
    assert calls == []                                                       # 收邮件时不重算
    with app.state.Session() as db:
        assert db.get(UserSetting, "owner").evidence_pending is True

    tag = '"test-owner"'
    assert c.get("/api/v1/dashboard", cookies=cookie, headers={"If-None-Match": tag}).status_code == 200   # 有待重算时不回 304
    assert calls == ["owner"]                                                # 三封邮件只重算一次
    with app.state.Session() as db:
        assert db.get(UserSetting, "owner").evidence_pending is False
    assert c.get("/api/v1/dashboard", cookies=cookie, headers={"If-None-Match": tag}).status_code == 304
    assert calls == ["owner"]


def test_daily_cron_merges_pending_order_emails(tmp_path, monkeypatch):
    from finance_api import plaid_service
    from finance_api.db.models import LedgerVersion, UserSetting
    url = f"sqlite:///{tmp_path / 'c.sqlite'}"
    migrate(url)
    application = create_app(Settings(database_url=url, cron_secret="cron-secret-synthetic"))
    calls = []
    monkeypatch.setattr(plaid_service, "publish_connected", lambda db, user_id, *a, **k: calls.append(user_id) or (None, False))
    with application.state.Session() as db:
        ensure_user(db, "owner", "owner")
        raw = raw_with(("a", 5_427, "2026-03-03", "Amazon.com", "shopping"))
        raw["version"] = "test-owner"
        publish_snapshot(db, "owner", snapshot_from_dict(raw), Rules())
        db.get(LedgerVersion, "test-owner").source_mode = "connected"
        db.add(UserSetting(user_id="owner", extra_banks=0, evidence_pending=True))
        db.commit()
    c = TestClient(application)
    assert c.get("/internal/cron/reports").status_code == 401
    assert c.get("/internal/cron/reports", headers={"Authorization": "Bearer cron-secret-synthetic"}).status_code == 200
    assert calls == ["owner"]
    with application.state.Session() as db:
        assert db.get(UserSetting, "owner").evidence_pending is False
