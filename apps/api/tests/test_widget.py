"""手机小组件：只读令牌（每人一个、只存哈希、可作废）和摘要接口。全部为合成数据。"""
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select

from finance_api.api.app import create_app
from finance_api.api.auth import COOKIE_NAME, issue_session
from finance_api.config import Settings
from finance_api.db.models import AuditLog, WidgetToken
from finance_api.db.session import migrate
from finance_api.ledger.model import snapshot_from_dict
from finance_api.ledger.rules import Rules
from finance_api.store import ensure_user, latest_version, publish_snapshot
from finance_api.widget import summary

from conftest import demo_raw


def make_app(tmp_path):
    url = f"sqlite:///{tmp_path / 't.sqlite'}"
    migrate(url)
    s = Settings(database_url=url, app_env="production", owner_user_id="owner", cookie_secure=False,
                 login_accounts=(("me", "pw-1", "owner"), ("pat", "pw-2", "pat")),
                 plaid_webhook_url="https://api.example.test/webhooks/plaid")
    app = create_app(s)
    with app.state.Session() as db:
        for uid in ("owner", "pat"):
            ensure_user(db, uid, "owner")
        publish_snapshot(db, "owner", snapshot_from_dict(demo_raw()), Rules())
        cookies = {uid: {COOKIE_NAME: issue_session(db, uid, 1)} for uid in ("owner", "pat")}
        db.commit()
    return app, cookies


def test_widget_token_reads_only_its_own_summary_and_can_be_revoked(tmp_path):
    app, cookies = make_app(tmp_path)
    c = TestClient(app)
    assert c.get("/api/v1/widget/token", cookies=cookies["owner"]).json() == {
        "configured": False, "createdAt": None, "lastUsedAt": None}
    assert c.post("/api/v1/widget/token", json={}, cookies=cookies["owner"]).status_code == 400   # 缺 Idempotency-Key
    assert c.post("/api/v1/widget/token", json={"x": 1}, headers={"Idempotency-Key": "k"},
                  cookies=cookies["owner"]).status_code == 400
    issued = c.post("/api/v1/widget/token", json={}, headers={"Idempotency-Key": "k1"}, cookies=cookies["owner"])
    assert issued.status_code == 201
    body = issued.json()
    assert body["endpoint"] == "https://api.example.test/internal/widget/summary"
    token = body["token"]

    assert c.get("/internal/widget/summary").status_code == 401
    assert c.get("/internal/widget/summary", headers={"Authorization": "Bearer wrong"}).status_code == 401
    r = c.get("/internal/widget/summary", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and "no-store" in r.headers["cache-control"]
    data = r.json()
    assert data["cutoff"] == "2026-03-06" and data["month"]["spentCents"] == 10000
    assert c.get("/api/v1/widget/token", cookies=cookies["owner"]).json()["lastUsedAt"] is not None

    # 令牌不能当登录用，也读不了看板
    assert c.get("/api/v1/dashboard", headers={"Authorization": f"Bearer {token}"}).status_code == 401

    # 别人的令牌只读别人的：pat 还没有已核账的数据
    other = c.post("/api/v1/widget/token", json={}, headers={"Idempotency-Key": "k2"}, cookies=cookies["pat"]).json()
    assert c.get("/internal/widget/summary", headers={"Authorization": f"Bearer {other['token']}"}).status_code == 503

    # 重新生成：旧令牌立即失效；作废后新令牌也失效
    again = c.post("/api/v1/widget/token", json={}, headers={"Idempotency-Key": "k3"}, cookies=cookies["owner"]).json()
    assert c.get("/internal/widget/summary", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert c.get("/internal/widget/summary", headers={"Authorization": f"Bearer {again['token']}"}).status_code == 200
    assert c.delete("/api/v1/widget/token", cookies=cookies["owner"]).status_code == 204
    assert c.get("/internal/widget/summary", headers={"Authorization": f"Bearer {again['token']}"}).status_code == 401
    with app.state.Session() as db:
        assert db.get(WidgetToken, "owner") is None
        assert all(again["token"] not in r.token_hash for r in db.scalars(select(WidgetToken)))
        actions = [a.action for a in db.scalars(select(AuditLog).where(AuditLog.user_id == "owner"))]
        assert actions.count("widget.token_issued") == 2 and "widget.token_revoked" in actions


def test_summary_is_small_and_has_no_account_names(tmp_path):
    app, _ = make_app(tmp_path)
    with app.state.Session() as db:
        dashboard = latest_version(db, "owner").dashboard
    dashboard["spending"]["pendingDays"] = [
        {"date": "2026-03-04", "totalCents": 300, "items": [{"merchant": "示例小店", "amountCents": 300}]},
        {"date": "2026-03-05", "totalCents": 1200, "items": [{"merchant": "示例咖啡", "categoryId": "dining", "amountCents": 1200}]}]
    dashboard["spending"]["incomeDays"] = [
        {"date": "2026-03-01", "totalCents": 50000, "items": [{"merchant": "示例雇主", "amountCents": 50000}]}]
    out = summary(dashboard, datetime(2026, 3, 7, 15, 0, tzinfo=timezone.utc))
    assert out["at"] == "2026-03-07T15:00:00Z"
    month = out["month"]
    assert (month["spentCents"], month["pendingCents"], month["incomeCents"]) == (10000, 1500, 50000)
    assert month["compare"]["label"] == "上月同期" and month["compare"]["cents"] == 9000
    assert month["compare"]["points"][:6] == [2000, 4200, 4200, 5100, 6700, 9000]
    # 昨日按洛杉矶日历：3 月 7 日上午的昨天是 3 月 6 日（报告日）
    assert out["yesterday"] == {"date": "2026-03-06", "spentCents": -500, "pendingCents": 0, "coverage": "complete"}
    assert [d["spentCents"] for d in month["days"]] == [4000, 5000, 0, 1500, 0, -500]
    assert month["days"][4]["pendingCents"] == 1200
    assert month["categories"][0] == {"id": "groceries", "label": "杂货", "netCents": 7000, "pendingCents": 0}
    assert next(c for c in month["categories"] if c["id"] == "dining")["pendingCents"] == 1200
    assert all(c["netCents"] + c["pendingCents"] > 0 for c in month["categories"])   # 净退款的类别不进（与网站饼图同口径）
    assert {"id": "pending_uncategorized", "label": "待入账·类别未定", "netCents": 0, "pendingCents": 300} in month["categories"]
    assert "shopping" not in [c["id"] for c in month["categories"]]
    assert out["week"]["spentCents"] == 12000 and out["outstandingCreditCardCents"] == 12000
    late = summary(dashboard, datetime(2026, 3, 9, 15, 0, tzinfo=timezone.utc))      # 报告日还没到昨天
    assert late["yesterday"] == {"date": "2026-03-08", "spentCents": None, "pendingCents": 0, "coverage": "unavailable"}
    # 最近几笔消费：新到旧，待入账（按消费日）排在同一天已入账之前；不列退款和收入
    recent = out["recent"]
    assert recent[0] == {"date": "2026-03-05", "merchant": "示例咖啡", "amountCents": 1200, "categoryId": "dining", "pending": True}
    assert recent[1]["date"] <= "2026-03-05" and not recent[1]["pending"]
    assert {"date": "2026-03-04", "merchant": "示例小店", "amountCents": 300, "categoryId": "pending_uncategorized", "pending": True} in recent
    assert len(recent) <= 8 and all(r["amountCents"] > 0 for r in recent)
    assert [r["date"] for r in recent] == sorted((r["date"] for r in recent), reverse=True)
    text = str(out)
    for name in ("示例雇主", "示例支票账户", "示例银行"):        # 收入方、账户名不出现
        assert name not in text
    import json
    assert len(json.dumps(out, ensure_ascii=False).encode()) < 6000


def test_contract_example_matches_what_the_summary_returns():
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parents[3] / "contracts/examples"
    dashboard = json.loads((root / "dashboard.json").read_text())
    sample = json.loads((root / "widget-token.json").read_text())["summary"]
    out = summary(dashboard, datetime(2026, 3, 7, 15, 0, tzinfo=timezone.utc))
    assert set(out) == set(sample) and set(out["month"]) == set(sample["month"])
    assert out["month"]["days"][0].keys() == sample["month"]["days"][0].keys()
    assert out["month"]["categories"][0].keys() == sample["month"]["categories"][0].keys()
    assert out["recent"] and out["recent"][0].keys() == sample["recent"][0].keys()
