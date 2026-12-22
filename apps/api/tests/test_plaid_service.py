"""项目自有 Plaid 接入：交换、加密保存、首次/增量同步、发布、失败保留快照、webhook 签名与重放。
全部对脚本化假服务（tests/fake_plaid.py），不是 Sandbox 实测。"""
import json
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from finance_api.api.app import create_app
from finance_api.api.auth import COOKIE_NAME, issue_session
from finance_api.config import Settings
from finance_api.crypto import TokenVault, generate_key
from finance_api.db.models import SourceConnection, SyncCursor, SyncJob
from finance_api.db.session import migrate
from finance_api.plaid_service import run_job, sandbox_link
from finance_api.services import enqueue_sync
from finance_api.store import ensure_user, latest_version

from fake_plaid import FakePlaid, ptx

NOW = datetime(2026, 3, 7, 18, 0, tzinfo=timezone.utc)  # PT 3 月 7 日 10:00 → 截止 3 月 6 日
USER = "sandbox-user"


@pytest.fixture
def env(tmp_path):
    url = f"sqlite:///{tmp_path / 'p.sqlite'}"
    migrate(url)
    settings = Settings(database_url=url, plaid_client_id="client-id-synthetic", plaid_secret="proxy-injected",
                        token_encryption_key=generate_key(), cookie_secure=False)
    app = create_app(settings)
    fake = FakePlaid()
    app.state.plaid_client = fake.client()
    fake.update_status = "HISTORICAL_UPDATE_COMPLETE"
    return app, settings, fake


def link(app, settings, fake):
    with app.state.Session() as db:
        ensure_user(db, USER, "test")
        conn = sandbox_link(db, app.state.plaid_client, TokenVault(settings.token_encryption_key), settings, USER,
                            "ins_109508", None, None, now=NOW)
        db.commit()
        return conn.id


def sync(app, settings, conn_id, **kw):
    with app.state.Session() as db:
        job = enqueue_sync(db, db.get(SourceConnection, conn_id), refresh=False)
        db.info.pop("after_commit", None)
        db.commit()
        job_id = job.id
    status = run_job(app.state.Session, settings, job_id, client=app.state.plaid_client, now=lambda: NOW, **kw)
    return status, job_id


def dashboard(app):
    with app.state.Session() as db:
        return latest_version(db, USER).dashboard


def test_link_stores_only_encrypted_token_and_first_sync_publishes(env):
    app, settings, fake = env
    fake.push(added=[ptx("t1", 12.34, "2026-03-02"), ptx("t2", 5.00, "2026-03-05", pending=True),
                     ptx("pay", 100.00, "2026-03-03", account="acc-chk", detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")])
    conn_id = link(app, settings, fake)
    status, _ = sync(app, settings, conn_id)
    assert status == "updated"
    # 凭据只走请求头；access token 不以明文落库
    assert all(r["headers"]["plaid-client-id"] == "client-id-synthetic" for r in fake.requests)
    assert all("secret" not in r["body"] and "client_id" not in r["body"] for r in fake.requests)
    with app.state.Session() as db:
        dump = json.dumps([list(row) for t in ("connections", "source_transactions", "audit_log", "ledger_versions", "sync_jobs")
                           for row in db.execute(text(f"select * from {t}"))], default=str)
        assert fake.access_token not in dump
    d = dashboard(app)
    assert d["sourceMode"] == "connected" and d["cutoff"] == "2026-03-06"
    assert d["month"]["categoryNetCents"] == 1234          # pending 与还款不计
    # 覆盖起点不早于各消费账户都已有交易的日期（3/3），因此近 7 日与本月都只算部分覆盖
    assert [i["kind"] for i in d["issues"]] == ["pending", "coverage", "coverage"]
    assert d["month"]["coverage"] == "partial"
    assert d["outstandingCreditCardCents"] == 12345 and d["pendingCardChargesCents"] > 0
    assert d["netWorthCents"] == 100000 - 12345 - d["pendingCardChargesCents"]   # 卡上待入账也算欠的钱
    conn = d["connections"][0]
    assert conn["institution"] == "First Platypus Bank" and conn["status"] == "ready"
    assert conn["transactionSourceUpdatedAt"] == "2026-03-07T15:00:00Z"
    assert conn["appLastSuccessfulReadAt"] == "2026-03-07T18:00:00Z"
    assert conn["coverage"] == {"from": "2026-03-02", "through": "2026-03-06"}  # 支票最早 3/3、信用卡最早 3/2，取最早者
    assert conn["accounts"][1]["balanceAsOf"].endswith("Z")   # 银行没给余额时间：用 App 读取余额的时间
    import check_contract
    check_contract.validate({"$ref": "#/components/schemas/Dashboard"}, d)


def test_resync_without_changes_keeps_version_and_no_duplicates(env):
    app, settings, fake = env
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    conn_id = link(app, settings, fake)
    sync(app, settings, conn_id)
    before = dashboard(app)["version"]
    status, job_id = sync(app, settings, conn_id)
    assert status == "no_changes" and dashboard(app)["version"] == before
    assert dashboard(app)["month"]["categoryNetCents"] == 1234


def test_pending_to_posted_modified_removed(env):
    app, settings, fake = env
    fake.push(added=[ptx("p1", 20.00, "2026-03-04", pending=True), ptx("t1", 10.00, "2026-03-02")])
    conn_id = link(app, settings, fake)
    sync(app, settings, conn_id)
    fake.push(added=[ptx("t2", 21.50, "2026-03-05", pending_id="p1")], removed=["p1"],
              modified=[ptx("t1", 11.00, "2026-03-02")])
    status, _ = sync(app, settings, conn_id)
    d = dashboard(app)
    assert status == "updated" and d["month"]["categoryNetCents"] == 1100 + 2150
    assert [i["kind"] for i in d["issues"]] == ["coverage", "coverage"]  # 已无 pending


def test_mutation_during_pagination_restarts_whole_round(env):
    app, settings, fake = env
    conn_id = link(app, settings, fake)
    fake.push(added=[ptx("a", 1.00, "2026-03-01")])
    fake.push(added=[ptx("b", 2.00, "2026-03-02")])
    fake.mutate_once = True
    status, _ = sync(app, settings, conn_id)
    assert status == "updated" and dashboard(app)["month"]["categoryNetCents"] == 300
    assert [c for c, _ in fake.log] == [None, "v1", None, "v1"]


def test_plaid_error_keeps_last_snapshot_and_cursor(env):
    app, settings, fake = env
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    conn_id = link(app, settings, fake)
    sync(app, settings, conn_id)
    dashboard_before = dashboard(app)
    fake.push(added=[ptx("t9", 99.00, "2026-03-03")])
    fake.errors["/accounts/get"] = "INTERNAL_SERVER_ERROR"   # 取完交易后失败 → 整个事务回滚
    status, job_id = sync(app, settings, conn_id)
    with app.state.Session() as db:
        assert db.get(SyncCursor, conn_id).cursor == "v1"
        assert db.get(SyncJob, job_id).message.startswith("Plaid 返回 INTERNAL_SERVER_ERROR")
    failed_view = dashboard(app)
    assert status == "failed" and failed_view["connections"][0]["status"] == "failed"
    assert failed_view["month"] == dashboard_before["month"]  # 金额仍是上次成功同步的数据
    status, _ = sync(app, settings, conn_id)                 # 下次从旧游标重放
    assert status == "updated" and dashboard(app)["month"]["categoryNetCents"] == 1234 + 9900
    assert dashboard(app)["connections"][0]["status"] == "ready"


def test_login_required_marks_reauth(env):
    app, settings, fake = env
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    conn_id = link(app, settings, fake)
    sync(app, settings, conn_id)
    fake.errors["/transactions/sync"] = "ITEM_LOGIN_REQUIRED"
    status, _ = sync(app, settings, conn_id)
    with app.state.Session() as db:
        conn = db.get(SourceConnection, conn_id)
        assert (conn.status, conn.last_error_code) == ("reauth_required", "ITEM_LOGIN_REQUIRED")
    d = dashboard(app)
    assert status == "failed" and d["month"]["categoryNetCents"] == 1234
    # 看板随之显示需重新授权；来源时间仍是上次成功同步的时间
    assert d["connections"][0]["status"] == "reauth_required"
    assert d["connections"][0]["appLastSuccessfulReadAt"] == "2026-03-07T18:00:00Z"


def wait_job(client, job_id, cookies):
    for _ in range(100):
        body = client.get(f"/api/v1/sync-jobs/{job_id}", cookies=cookies).json()
        if body["status"] not in ("queued", "running"):
            return body
        time.sleep(0.02)
    raise AssertionError("作业未完成")


def test_webhook_signature_replay_and_sync(env):
    app, settings, fake = env
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    conn_id = link(app, settings, fake)
    client = TestClient(app)
    with app.state.Session() as db:
        token = issue_session(db, USER, 1)
        db.commit()
    cookies = {COOKIE_NAME: token}
    body = json.dumps({"webhook_type": "TRANSACTIONS", "webhook_code": "SYNC_UPDATES_AVAILABLE",
                       "item_id": fake.item_id, "initial_update_complete": True,
                       "historical_update_complete": True, "environment": "sandbox"}).encode()
    jwt = fake.sign(body)
    r = client.post("/webhooks/plaid", content=body, headers={"Plaid-Verification": jwt})
    assert r.status_code == 200 and "job" in r.json()
    assert wait_job(client, r.json()["job"], cookies)["status"] == "updated"
    r2 = client.post("/webhooks/plaid", content=body, headers={"Plaid-Verification": jwt})
    assert r2.json() == {"ok": True, "duplicate": True}
    assert client.post("/webhooks/plaid", content=body).status_code == 401
    assert client.post("/webhooks/plaid", content=body + b" ", headers={"Plaid-Verification": jwt}).status_code == 401
    old = fake.sign(body, iat=time.time() - 600)
    assert client.post("/webhooks/plaid", content=body, headers={"Plaid-Verification": old}).status_code == 401
    forged = FakePlaid().sign(body)  # 另一把私钥签名
    assert client.post("/webhooks/plaid", content=body, headers={"Plaid-Verification": forged}).status_code == 401
    # ITEM 错误 webhook → 需重新授权
    err = json.dumps({"webhook_type": "ITEM", "webhook_code": "ERROR", "item_id": fake.item_id,
                      "error": {"error_code": "ITEM_LOGIN_REQUIRED"}}).encode()
    assert client.post("/webhooks/plaid", content=err, headers={"Plaid-Verification": fake.sign(err)}).status_code == 200
    with app.state.Session() as db:
        assert db.get(SourceConnection, conn_id).status == "reauth_required"


def test_request_update_via_api_requires_refresh_capability(env, tmp_path):
    app, settings, fake = env
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    conn_id = link(app, settings, fake)
    client = TestClient(app)
    with app.state.Session() as db:
        token = issue_session(db, USER, 1)
        db.commit()
    c = {COOKIE_NAME: token}
    r = client.post("/api/v1/sync-jobs", json={"connectionId": conn_id}, headers={"Idempotency-Key": "a"}, cookies=c)
    assert r.status_code == 409 and r.json()["code"] == "UNSUPPORTED"     # 未开通 refresh
    with app.state.Session() as db:
        db.get(SourceConnection, conn_id).can_request_update = True
        db.commit()
    r = client.post("/api/v1/sync-jobs", json={"connectionId": conn_id}, headers={"Idempotency-Key": "b"}, cookies=c)
    assert r.status_code == 202 and r.json()["status"] == "queued"
    done = wait_job(client, r.json()["id"], c)
    assert done["status"] == "updated" and done["resultVersion"].startswith("connected-2026-")
    assert any(q["path"] == "/transactions/refresh" for q in fake.requests)
    assert fake.access_token not in json.dumps(client.get("/api/v1/dashboard", cookies=c).json())


def test_production_refuses_sandbox():
    with pytest.raises(RuntimeError):
        Settings(app_env="production", plaid_env="sandbox", plaid_client_id="x")


def test_dev_link_routes_absent_in_production(tmp_path):
    url = f"sqlite:///{tmp_path / 'x.sqlite'}"
    migrate(url)
    app = create_app(Settings(database_url=url, app_env="production", owner_user_id="o", plaid_env="production"))
    assert TestClient(app).get("/dev/plaid/link").status_code == 404


def test_loan_account_activity_is_balance_only_and_restaurant_refund_reviewed(env):
    """Sandbox 实测出的两类：贷款账户的还款/利息不进消费或待核实；支票上的餐厅流入未配对 → 待核实。"""
    app, settings, fake = env
    fake.accounts.append({"account_id": "acc-loan", "name": "合成车贷", "type": "loan", "subtype": "auto",
                          "balances": {"current": 5000.00, "available": None, "limit": None,
                                       "iso_currency_code": "USD", "last_updated_datetime": None}})
    fake.push(added=[
        ptx("early", 1.00, "2026-02-01"),
        ptx("int", 12.00, "2026-03-02", account="acc-loan", detailed="BANK_FEES_INTEREST_CHARGE", name="Interest charged"),
        ptx("loanpay", -300.00, "2026-03-03", account="acc-loan", detailed="LOAN_PAYMENTS_CAR_PAYMENT", name="合成车贷还款"),
        ptx("intp", 3.00, "2026-03-05", account="acc-loan", pending=True, detailed="BANK_FEES_INTEREST_CHARGE"),
        {**ptx("rref", -8.00, "2026-03-04", account="acc-chk", detailed="FOOD_AND_DRINK_RESTAURANT", name="合成餐厅"),
         "payment_channel": "other"},
    ])
    conn_id = link(app, settings, fake)
    sync(app, settings, conn_id)
    d = dashboard(app)
    assert d["month"]["categoryNetCents"] == 0
    assert [i["kind"] for i in d["issues"] if i["kind"] != "coverage"] == ["refund_unmatched"]
    assert d["connections"][0]["coverage"]["from"] == "2026-02-01"  # 现金/信用卡账户中最早一笔（信用卡 2/1）；贷款账户不计
    assert d["liabilitiesCents"] == 12345 + 500000


def test_refresh_unavailable_still_pulls_and_keeps_connection_status(env):
    app, settings, fake = env
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    conn_id = link(app, settings, fake)
    fake.errors["/transactions/refresh"] = "PRODUCT_NOT_ENABLED"   # Trial 等方案可能没开通刷新
    status, job_id = sync(app, settings, conn_id, refresh=True)
    assert status == "updated"
    with app.state.Session() as db:
        conn, job = db.get(SourceConnection, conn_id), db.get(SyncJob, job_id)
        assert conn.status == "ready" and conn.last_error_code is None
        assert "银行刷新暂不可用（PRODUCT_NOT_ENABLED）" in job.message and "新增 1" in job.message
    # 需要重新登录的错误仍按原逻辑处理
    fake.errors["/transactions/refresh"] = "ITEM_LOGIN_REQUIRED"
    status, _ = sync(app, settings, conn_id, refresh=True)
    with app.state.Session() as db:
        assert status == "failed" and db.get(SourceConnection, conn_id).status == "reauth_required"


def test_existing_connection_follows_refresh_switch(env):
    app, settings, fake = env
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    conn_id = link(app, settings, fake)
    sync(app, settings, conn_id)
    with app.state.Session() as db:
        assert db.get(SourceConnection, conn_id).can_request_update is False
    from dataclasses import replace
    sync(app, replace(settings, plaid_refresh_enabled=True), conn_id)   # 部署时打开 PLAID_REFRESH_ENABLED
    with app.state.Session() as db:
        assert db.get(SourceConnection, conn_id).can_request_update is True
    assert any(c["canRequestUpdate"] for c in dashboard(app)["connections"])


def test_unreadable_token_marks_connection_and_allows_local_removal(env):
    from dataclasses import replace
    from finance_api import connections
    app, settings, fake = env
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    conn_id = link(app, settings, fake)          # 用旧密钥加密保存
    rotated = replace(settings, token_encryption_key=generate_key())   # 换了密钥且没保留旧的
    status, job_id = sync(app, rotated, conn_id)
    assert status == "failed"
    with app.state.Session() as db:
        conn, job = db.get(SourceConnection, conn_id), db.get(SyncJob, job_id)
        assert conn.status == "failed" and conn.last_error_code == "TOKEN_UNREADABLE"
        assert "重新连接银行" in job.message
    calls = len(fake.requests)
    with app.state.Session() as db:
        connections.remove(db, USER, conn_id, rotated, app.state.plaid_client, now=NOW)
        db.commit()
    with app.state.Session() as db:
        assert db.get(SourceConnection, conn_id) is None
    assert not any(q["path"] == "/item/remove" for q in fake.requests[calls:])   # 无法在 Plaid 侧撤销，只删本地


def test_dashboard_recomputes_once_after_ledger_logic_upgrade(env):
    """记账逻辑升级（RULES_VERSION 变了）后，读取看板时用同一份数据重算一次，不用等下次同步。"""
    from finance_api.ledger.rules import RULES_VERSION
    app, settings, fake = env
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    conn_id = link(app, settings, fake)
    assert sync(app, settings, conn_id)[0] == "updated"
    with app.state.Session() as db:
        old = latest_version(db, USER)
        stale_id = old.id[:-12] + "0" * 12          # 模拟旧逻辑算出的版本（摘要不同、规则版本旧）
        db.execute(text("UPDATE ledger_versions SET id = :new, rules_version = '1.0.0' WHERE id = :old"),
                   {"new": stale_id, "old": old.id})
        token = issue_session(db, USER, 1)
        db.commit()
    client = TestClient(app)
    body = client.get("/api/v1/dashboard", cookies={COOKIE_NAME: token}).json()
    assert body["version"] != stale_id
    with app.state.Session() as db:
        row = latest_version(db, USER)
        assert row.id == body["version"] and row.rules_version == RULES_VERSION
    assert client.get("/api/v1/dashboard", cookies={COOKIE_NAME: token}).json()["version"] == body["version"]  # 只重算一次


def test_unchanged_resync_skips_reading_all_transactions(env, monkeypatch):
    """省数据库流量：交易、余额、连接状态都没变且看板是今天的，同步不再把全部交易读一遍；
    有变化时也只读一遍（商户识别和发布共用）；跨天后仍会重发，让截止日跟上。"""
    import finance_api.plaid_service as ps
    from datetime import timedelta
    app, settings, fake = env
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    conn_id = link(app, settings, fake)
    sync(app, settings, conn_id)
    reads = []
    real = ps.build_connected_raw
    monkeypatch.setattr(ps, "build_connected_raw", lambda *a, **k: reads.append(1) or real(*a, **k))
    before = dashboard(app)["version"]
    status, _ = sync(app, settings, conn_id)
    assert (status, reads) == ("no_changes", []) and dashboard(app)["version"] == before
    fake.push(added=[ptx("t2", 5.00, "2026-03-05")])
    status, _ = sync(app, settings, conn_id)
    assert (status, len(reads)) == ("updated", 1)
    assert dashboard(app)["month"]["categoryNetCents"] == 1734
    with app.state.Session() as db:
        job = enqueue_sync(db, db.get(SourceConnection, conn_id), refresh=False)
        db.info.pop("after_commit", None)
        db.commit()
        job_id = job.id
    run_job(app.state.Session, settings, job_id, client=app.state.plaid_client, now=lambda: NOW + timedelta(days=1))
    assert len(reads) == 2 and dashboard(app)["cutoff"] == "2026-03-07"
