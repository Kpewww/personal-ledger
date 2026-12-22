"""契约 /connections/*：真实 Plaid 路径（对脚本化假服务）。演示路径由 tests/test_api.py 的契约套件覆盖。"""
import json
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from finance_api.api.app import create_app
from finance_api.api.auth import COOKIE_NAME, issue_session
from finance_api.config import DEMO_SNAPSHOT, Settings
from finance_api.crypto import generate_key
from finance_api.db.models import SourceConnection, SourceTransaction, SyncCursor
from finance_api.db.session import migrate
from finance_api.ledger.model import snapshot_from_dict
from finance_api.ledger.rules import Rules
from finance_api.store import ensure_user, latest_version, publish_snapshot

from fake_plaid import FakePlaid, ptx

USER = "owner-1"


def setup(tmp_path, **overrides):
    url = f"sqlite:///{tmp_path / 'c.sqlite'}"
    migrate(url)
    values = dict(database_url=url, plaid_client_id="client-id-synthetic", plaid_secret="proxy-injected",
                  token_encryption_key=generate_key(), cookie_secure=False)
    values.update(overrides)
    app = create_app(Settings(**values))
    fake = FakePlaid()
    fake.update_status = "HISTORICAL_UPDATE_COMPLETE"
    app.state.plaid_client = fake.client()
    with app.state.Session() as db:
        ensure_user(db, USER, "owner")
        token = issue_session(db, USER, 1)
        db.commit()
    client = TestClient(app)
    client.cookies.set(COOKIE_NAME, token)
    return app, fake, client


def post(client, path, body, key):
    return client.post("/api/v1" + path, json=body, headers={"Idempotency-Key": key})


def wait(client, job_id):
    for _ in range(200):
        body = client.get(f"/api/v1/sync-jobs/{job_id}").json()
        if body["status"] not in ("queued", "running"):
            return body
        time.sleep(0.02)
    raise AssertionError("作业未完成")


def test_link_create_exchange_sync_reauth_and_delete(tmp_path):
    app, fake, client = setup(tmp_path)
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    r = post(client, "/connections/link-token", {}, "a")
    assert r.status_code == 201
    assert r.json() == {"linkToken": "link-sandbox-synthetic", "expiration": "2026-03-07T20:00:00Z", "mode": "create",
                        "connectionId": None, "environment": "sandbox"}
    created = post(client, "/connections/exchange", {"publicToken": "public-sandbox-synthetic"}, "b")
    assert created.status_code == 202
    body = created.json()
    conn_id = body["connection"]["id"]
    assert body["connection"] == {"id": conn_id, "institution": "First Platypus Bank", "status": "syncing"}
    assert wait(client, body["job"]["id"])["status"] == "updated"
    d = client.get("/api/v1/dashboard").json()
    assert d["sourceMode"] == "connected" and d["connections"][0]["id"] == conn_id
    # 幂等重放；换新键重复提交同一 public token → 400
    assert post(client, "/connections/exchange", {"publicToken": "public-sandbox-synthetic"}, "b").json() == body
    again = post(client, "/connections/exchange", {"publicToken": "public-sandbox-synthetic"}, "c")
    assert again.status_code == 400 and again.json()["code"] == "BAD_REQUEST"
    # 任何响应都不含 access token
    assert fake.access_token not in json.dumps([r.json(), body, d])
    # 重新授权：update mode 的 link token 带上 access token 请求，响应里没有
    with app.state.Session() as db:
        db.get(SourceConnection, conn_id).status = "reauth_required"
        db.commit()
    upd = post(client, "/connections/link-token", {"connectionId": conn_id}, "d")
    assert upd.status_code == 201 and upd.json()["mode"] == "update" and upd.json()["connectionId"] == conn_id
    assert fake.requests[-1]["body"]["access_token"] == fake.access_token and "products" not in fake.requests[-1]["body"]
    repaired = post(client, "/connections/exchange", {"connectionId": conn_id}, "e")
    assert repaired.status_code == 202 and repaired.json()["connection"]["status"] == "syncing"
    wait(client, repaired.json()["job"]["id"])
    assert client.get("/api/v1/dashboard").json()["connections"][0]["status"] == "ready"
    # 撤销：上游 item/remove，删除密文与同步数据，发布不含该连接的版本
    assert client.delete(f"/api/v1/connections/{conn_id}").status_code == 204
    assert fake.removed
    with app.state.Session() as db:
        assert db.get(SourceConnection, conn_id) is None and db.get(SyncCursor, conn_id) is None
        assert db.scalar(select(func.count()).select_from(SourceTransaction)) == 0
        assert fake.access_token not in json.dumps([list(r) for r in db.execute(text("select * from connections"))])
    d = client.get("/api/v1/dashboard").json()
    assert d["connections"] == [] and d["balanceCoverage"] == "unavailable" and d["month"]["personalNetCents"] is None
    assert client.delete(f"/api/v1/connections/{conn_id}").status_code == 404


def test_link_errors(tmp_path):
    app, fake, client = setup(tmp_path)
    with app.state.Session() as db:
        raw = json.loads(DEMO_SNAPSHOT.read_text())
        raw["version"], raw["sourceMode"] = "snap-v1", "verified_snapshot"
        publish_snapshot(db, USER, snapshot_from_dict(raw), Rules())
        db.commit()
    assert post(client, "/connections/link-token", {"connectionId": "nope"}, "1").status_code == 404
    r = post(client, "/connections/link-token", {"connectionId": "demo-b"}, "2")
    assert r.status_code == 409 and r.json()["code"] == "UNSUPPORTED"
    r = post(client, "/connections/link-token", {"connectionId": "demo-a"}, "2b")  # 快照连接即使可刷新也不是 Plaid
    assert r.status_code == 409
    assert post(client, "/connections/link-token", {"products": ["auth"]}, "3").status_code == 400
    assert post(client, "/connections/exchange", {"publicToken": "x", "connectionId": "demo-a"}, "4").status_code == 400
    assert post(client, "/connections/exchange", {"publicToken": "bad-token"}, "5").json()["code"] == "BAD_REQUEST"
    r = client.delete("/api/v1/connections/demo-b")
    assert r.status_code == 409 and r.json()["code"] == "UNSUPPORTED"
    assert client.post("/api/v1/connections/link-token", json={}).status_code == 400  # 缺幂等键


def test_link_unavailable_without_plaid_config(tmp_path):
    app, fake, client = setup(tmp_path, plaid_client_id=None, plaid_secret=None)
    app.state.plaid_client = None
    r = post(client, "/connections/link-token", {}, "a")
    assert r.status_code == 503 and r.json()["code"] == "SOURCE_UNAVAILABLE"
    r = post(client, "/connections/exchange", {"publicToken": "public-x"}, "b")
    assert r.status_code == 503


def test_upstream_failure_on_delete_keeps_connection(tmp_path):
    app, fake, client = setup(tmp_path)
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    body = post(client, "/connections/exchange", {"publicToken": "public-sandbox-synthetic"}, "b").json()
    wait(client, body["job"]["id"])
    fake.errors["/item/remove"] = "INTERNAL_SERVER_ERROR"
    r = client.delete(f"/api/v1/connections/{body['connection']['id']}")
    assert r.status_code == 503
    with app.state.Session() as db:
        assert db.get(SourceConnection, body["connection"]["id"]) is not None


def test_public_token_reuse_rejected_even_if_upstream_accepts(tmp_path):
    app, fake, client = setup(tmp_path)
    fake.allow_token_reuse = True
    fake.push(added=[ptx("t1", 1.00, "2026-03-02")])
    first = post(client, "/connections/exchange", {"publicToken": "public-sandbox-synthetic"}, "k1")
    assert first.status_code == 202
    wait(client, first.json()["job"]["id"])
    again = post(client, "/connections/exchange", {"publicToken": "public-sandbox-synthetic"}, "k2")
    assert again.status_code == 400
    with app.state.Session() as db:  # 只存哈希
        assert "public-sandbox-synthetic" not in json.dumps([list(r) for r in db.execute(text("select * from webhook_events"))])


def test_not_ready_first_sync_retries_without_webhook(tmp_path):
    app, fake, client = setup(tmp_path)
    app.state.not_ready_delay = 0.05
    fake.update_status = "NOT_READY"
    body = post(client, "/connections/exchange", {"publicToken": "public-sandbox-synthetic"}, "k").json()
    wait(client, body["job"]["id"])
    fake.push(added=[ptx("t1", 7.00, "2026-03-02")])
    fake.update_status = "HISTORICAL_UPDATE_COMPLETE"
    for _ in range(200):
        d = client.get("/api/v1/dashboard").json()
        if d["connections"][0]["status"] == "ready":
            break
        time.sleep(0.02)
    assert d["connections"][0]["status"] == "ready"
    assert d["connections"][0]["accounts"] and len([q for q in fake.requests if q["path"] == "/transactions/sync"]) >= 2


def test_republishing_old_content_repoints_latest(tmp_path):
    app, fake, client = setup(tmp_path)
    with app.state.Session() as db:
        raw = json.loads(DEMO_SNAPSHOT.read_text())
        raw["version"], raw["sourceMode"], raw["reports"] = "s-v1", "verified_snapshot", []
        publish_snapshot(db, USER, snapshot_from_dict(raw), Rules())
        raw2 = dict(raw, version="s-v2", cutoff="2026-03-05")
        publish_snapshot(db, USER, snapshot_from_dict(raw2), Rules())
        publish_snapshot(db, USER, snapshot_from_dict(raw), Rules())  # 回到 v1 的内容
        db.commit()
        assert latest_version(db, USER).id == "s-v1"


def test_first_use_gets_empty_dashboard_and_redirect_uri_is_sent(tmp_path):
    app, fake, client = setup(tmp_path, plaid_redirect_uri="http://localhost:3000/")
    r = client.get("/api/v1/dashboard")
    assert r.status_code == 200
    d = r.json()
    assert d["connections"] == [] and d["month"]["coverage"] == "unavailable" and d["month"]["personalNetCents"] is None
    import check_contract
    check_contract.validate({"$ref": "#/components/schemas/Dashboard"}, d)
    assert client.get("/api/v1/dashboard").json()["version"] == d["version"]   # 不重复发布
    post(client, "/connections/link-token", {}, "r")
    assert fake.requests[-1]["body"]["redirect_uri"] == "http://localhost:3000/"


def test_reauth_back_to_identical_data_reuses_version(tmp_path):
    """浏览器联调发现：重新授权后数据与旧版本相同，旧代码抛 VersionConflict，作业卡在 running。"""
    app, fake, client = setup(tmp_path)
    fake.push(added=[ptx("t1", 12.34, "2026-03-02")])
    body = post(client, "/connections/exchange", {"publicToken": "public-sandbox-synthetic"}, "a").json()
    wait(client, body["job"]["id"])
    ok_version = client.get("/api/v1/dashboard").json()["version"]
    conn_id = body["connection"]["id"]
    fake.errors["/transactions/sync"] = "ITEM_LOGIN_REQUIRED"
    with app.state.Session() as db:
        db.get(SourceConnection, conn_id).can_request_update = True
        db.commit()
    job = post(client, "/sync-jobs", {"connectionId": conn_id}, "b").json()
    assert wait(client, job["id"])["status"] == "failed"
    with app.state.Session() as db:  # 还原为原值，保证除连接状态外数据与旧版本完全相同
        db.get(SourceConnection, conn_id).can_request_update = False
        db.commit()
    repaired = post(client, "/connections/exchange", {"connectionId": conn_id}, "c").json()
    done = wait(client, repaired["job"]["id"])
    assert done["status"] == "updated" and done["resultVersion"] == ok_version
    d = client.get("/api/v1/dashboard").json()
    assert d["version"] == ok_version and d["connections"][0]["status"] == "ready"


def test_unexpected_error_fails_job_instead_of_hanging(tmp_path, monkeypatch):
    import finance_api.plaid_service as ps
    app, fake, client = setup(tmp_path)
    fake.push(added=[ptx("t1", 1.00, "2026-03-02")])
    monkeypatch.setattr(ps, "_store_accounts", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("synthetic")))
    body = post(client, "/connections/exchange", {"publicToken": "public-sandbox-synthetic"}, "a").json()
    done = wait(client, body["job"]["id"])
    assert done["status"] == "failed" and "内部错误" in done["message"]


def test_stale_and_interrupted_jobs_do_not_block(tmp_path):
    from datetime import datetime, timedelta, timezone
    from finance_api.db.models import SyncJob
    app, fake, client = setup(tmp_path)
    fake.push(added=[ptx("t1", 1.00, "2026-03-02")])
    body = post(client, "/connections/exchange", {"publicToken": "public-sandbox-synthetic"}, "a").json()
    wait(client, body["job"]["id"])
    conn_id = body["connection"]["id"]
    with app.state.Session() as db:
        db.add(SyncJob(id="job_stuck", user_id=USER, connection_id=conn_id, status="running",
                       updated_at=datetime.now(timezone.utc) - timedelta(minutes=30)))
        db.commit()
    repaired = post(client, "/connections/exchange", {"connectionId": conn_id}, "b").json()
    assert repaired["job"]["id"] != "job_stuck"
    assert client.get("/api/v1/sync-jobs/job_stuck").json()["status"] == "failed"
    with app.state.Session() as db:
        db.add(SyncJob(id="job_orphan", user_id=USER, connection_id=conn_id, status="queued"))
        db.commit()
    app2 = create_app(app.state.settings)   # 模拟服务重启
    with app2.state.Session() as db:
        assert db.get(SyncJob, "job_orphan").status == "failed"


def test_second_link_of_same_institution_is_rejected_and_revoked(tmp_path):
    """浏览器联调实测：同一机构连两次会产生第二个 Item，账户和交易被重复计算。"""
    app, fake, client = setup(tmp_path)
    fake.push(added=[ptx("t1", 10.00, "2026-03-02")])
    first = post(client, "/connections/exchange", {"publicToken": "public-sandbox-a"}, "a").json()
    wait(client, first["job"]["id"])
    before = client.get("/api/v1/dashboard").json()
    fake.next_item_ids = ["item-synthetic-0002"]
    r = post(client, "/connections/exchange", {"publicToken": "public-sandbox-b"}, "b")
    assert r.status_code == 409 and r.json()["code"] == "UNSUPPORTED" and "重新连接" in r.json()["message"]
    assert fake.removed                                    # 新 Item 已在 Plaid 侧撤销
    assert fake.requests[-1]["path"] == "/item/remove"
    with app.state.Session() as db:
        assert db.scalar(select(func.count()).select_from(SourceConnection)) == 1
    after = client.get("/api/v1/dashboard").json()
    assert after["version"] == before["version"] and len(after["connections"]) == 1
