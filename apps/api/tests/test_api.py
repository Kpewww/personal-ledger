"""HTTP：同一套 tools/check_contract.py 对真实服务（uvicorn + 迁移后的库）原样对测，另测身份与版本。"""
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
import uvicorn
from fastapi.testclient import TestClient

from finance_api.api.app import create_app
from finance_api.api.auth import COOKIE_NAME, issue_session
from finance_api.config import DEMO_SNAPSHOT, DEMO_USER_ID, Settings
from finance_api.db.models import SessionToken
from finance_api.db.session import migrate
from finance_api.ledger.model import snapshot_from_dict
from finance_api.ledger.rules import Rules
from finance_api.store import ensure_user, publish_snapshot

from conftest import demo_raw, make_raw


def prepared(tmp_path, **overrides):
    url = f"sqlite:///{tmp_path / 'api.sqlite'}"
    migrate(url)
    settings = Settings(database_url=url, **overrides)
    app = create_app(settings)
    with app.state.Session() as db:
        ensure_user(db, DEMO_USER_ID, "test")
        publish_snapshot(db, DEMO_USER_ID, snapshot_from_dict(demo_raw()), Rules())
        db.commit()
    return app


def test_contract_suite_against_real_service(tmp_path):
    import check_contract

    app = prepared(tmp_path, demo_mode=True)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        check_contract.reconcile()
        check_contract.check_examples()
        assert check_contract.check_http(f"http://127.0.0.1:{port}/api/v1") == 99
    finally:
        server.should_exit = True
        thread.join(5)


def test_production_requires_owner_session(tmp_path):
    app = prepared(tmp_path, app_env="production", owner_user_id="owner-1")
    client = TestClient(app)
    r = client.get("/api/v1/dashboard", headers={"X-Demo-Scenario": "signed-out"})
    assert r.status_code == 401 and r.json()["code"] == "UNAUTHENTICATED"
    assert "no-store" in r.headers["cache-control"]
    with app.state.Session() as db:
        ensure_user(db, "owner-1", "owner")
        ensure_user(db, "someone", "owner")
        owner = issue_session(db, "owner-1", 1)
        other = issue_session(db, "someone", 1)
        test_user = issue_session(db, DEMO_USER_ID, 1)
        expired = issue_session(db, "owner-1", 1)
        from finance_api.api.auth import hash_token
        db.get(SessionToken, hash_token(expired)).expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    assert client.get("/api/v1/dashboard", cookies={COOKIE_NAME: other}).status_code == 403
    assert client.get("/api/v1/dashboard", cookies={COOKIE_NAME: test_user}).status_code == 403  # 测试身份在生产中拒绝
    assert client.get("/api/v1/dashboard", cookies={COOKIE_NAME: expired}).status_code == 401
    assert client.get("/api/v1/dashboard", cookies={COOKIE_NAME: "forged"}).status_code == 401
    r = client.get("/api/v1/dashboard", cookies={COOKIE_NAME: owner})
    # 本人尚无数据：得到空的初始看板，绝不会拿到合成用户的数据
    assert r.status_code == 200 and r.json()["sourceMode"] == "connected" and r.json()["connections"] == []
    assert r.json()["version"] != "demo-2026-03-06-v1"
    # 演示场景头在非演示模式下无效
    r = client.get("/api/v1/reports", cookies={COOKIE_NAME: owner}, headers={"X-Demo-Scenario": "forbidden"})
    assert r.status_code == 200 and r.json() == {"reports": []}


def test_demo_mode_refused_in_production():
    with pytest.raises(RuntimeError):
        Settings(app_env="production", demo_mode=True)


def test_users_are_isolated(tmp_path):
    app = prepared(tmp_path)
    client = TestClient(app)
    with app.state.Session() as db:
        ensure_user(db, "other", "test")
        token = issue_session(db, "other", 1)
        db.commit()
    c = {COOKIE_NAME: token}
    assert client.get("/api/v1/subscriptions?version=demo-2026-03-06-v1", cookies=c).json()["code"] == "VERSION_EXPIRED"
    assert client.get("/api/v1/reports/demo-w-20260306-r1", cookies=c).status_code == 404
    r = client.post("/api/v1/sync-jobs", json={"connectionId": "demo-a"}, headers={"Idempotency-Key": "k"}, cookies=c)
    assert r.status_code == 404


def test_new_version_keeps_old_until_pruned_and_frozen_report_unchanged(tmp_path):
    app = prepared(tmp_path, demo_mode=True)
    client = TestClient(app)
    report_before = client.get("/api/v1/reports/demo-w-20260306-r1").json()
    raw = demo_raw()
    raw["version"], raw["reports"] = "demo-2026-03-06-v2", []
    raw["transactions"].append({"id": "late", "accountId": "card-a", "status": "posted", "postedOn": "2026-03-06",
                                "amountCents": 700, "merchant": "示例餐厅", "category": "dining",
                                "diningChannel": "restaurant", "channel": "card"})
    with app.state.Session() as db:
        publish_snapshot(db, DEMO_USER_ID, snapshot_from_dict(raw), Rules(), retention=1)
        db.commit()
    latest = client.get("/api/v1/dashboard").json()
    assert latest["version"] == "demo-2026-03-06-v2" and latest["month"]["personalNetCents"] == 10700
    r = client.get("/api/v1/subscriptions?version=demo-2026-03-06-v1")
    assert r.status_code == 409 and r.json()["code"] == "VERSION_EXPIRED"   # 已被回收
    assert client.get("/api/v1/reports/demo-w-20260306-r1").json() == report_before  # 冻结报告不随新版本变化


def test_republishing_same_version_with_different_content_is_refused(tmp_path):
    from finance_api.store import VersionConflict
    app = prepared(tmp_path)
    raw = demo_raw()
    raw["transactions"][0]["amountCents"] += 1
    with app.state.Session() as db, pytest.raises(VersionConflict):
        publish_snapshot(db, DEMO_USER_ID, snapshot_from_dict(raw), Rules())


def test_sync_rate_limit_and_unsupported(tmp_path):
    app = prepared(tmp_path, demo_mode=True, sync_jobs_per_hour=2)
    client = TestClient(app)
    for i in range(2):
        r = client.post("/api/v1/sync-jobs", json={"connectionId": "demo-a"}, headers={"Idempotency-Key": f"k{i}"})
        assert r.status_code == 202 and r.json()["status"] == "no_changes"
        assert r.json()["resultVersion"] == "demo-2026-03-06-v1"
    r = client.post("/api/v1/sync-jobs", json={"connectionId": "demo-a"}, headers={"Idempotency-Key": "k9"})
    assert r.status_code == 429 and r.json()["code"] == "RATE_LIMITED"
    r = client.post("/api/v1/sync-jobs", json={"connectionId": "demo-b"}, headers={"Idempotency-Key": "kb"})
    assert r.json()["code"] == "UNSUPPORTED"
    r = client.post("/api/v1/sync-jobs", content=b"[]", headers={"Idempotency-Key": "x", "Content-Type": "application/json"})
    assert r.status_code == 400
    r = client.post("/api/v1/sync-jobs", json={"connectionId": "demo-a"})
    assert r.status_code == 400  # 缺 Idempotency-Key


def test_chatgpt_save_rejects_evidence_not_in_ledger(tmp_path):
    app = prepared(tmp_path, demo_mode=True)
    client = TestClient(app)
    period = {"from": "2026-03-01", "through": "2026-03-06"}
    body = {"origin": "chatgpt", "version": "demo-2026-03-06-v1", "period": period, "question": "合成问题", "answer": "合成回答",
            "evidence": [{"label": "本月个人净消费", "valueCents": 99999, "field": "month.personalNetCents", "period": period}]}
    r = client.post("/api/v1/analyses", json=body, headers={"Idempotency-Key": "s"})
    assert r.status_code == 400
    body["evidence"][0]["valueCents"] = 10000
    r = client.post("/api/v1/analyses", json=body, headers={"Idempotency-Key": "s2"})
    assert r.status_code == 201 and client.get(f"/api/v1/analyses/{r.json()['id']}").json() == r.json()


def test_unknown_question_reports_ai_unavailable(tmp_path):
    client = TestClient(prepared(tmp_path, demo_mode=True))
    r = client.post("/api/v1/analysis/ask", json={"question": "本月餐饮增加了多少？", "version": "demo-2026-03-06-v1"},
                    headers={"Idempotency-Key": "q"})
    assert r.status_code == 503 and r.json()["code"] == "AI_UNAVAILABLE"
    r = client.post("/api/v1/analysis/ask", json={"question": "为什么分类图比本月净消费高？", "version": "gone"},
                    headers={"Idempotency-Key": "q2"})
    assert r.status_code == 409
