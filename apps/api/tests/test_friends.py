"""给朋友用：邀请注册、名额与申请、AI 同意、银行上限、导出与删除、管理员接口。全部为合成账号。"""
import json
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from finance_api import accounts
from finance_api.api.app import create_app
from finance_api.config import Settings
from finance_api.db import models as m
from finance_api.db.session import migrate
from finance_api.store import ensure_user

OWNER_PW = "owner-synthetic-pass"
PAT_PW = "pat-synthetic-pass"


def make(tmp_path, **kw):
    url = f"sqlite:///{tmp_path / 'f.sqlite'}"
    migrate(url)
    s = Settings(database_url=url, owner_user_id="owner", cookie_secure=False, app_base_url="https://ledger.example.test",
                 login_accounts=(("me", OWNER_PW, "owner"), ("pat", PAT_PW, "pat")), **kw)
    app = create_app(s)
    with app.state.Session() as db:
        ensure_user(db, "owner", "owner")
        db.commit()
    return app, s


def login(app, username, password):
    c = TestClient(app, base_url="https://testserver")
    r = c.post("/api/v1/session/password", json={"username": username, "password": password},
               headers={"Idempotency-Key": "l-" + username})
    assert r.status_code == 200, r.text
    return c


def invite(owner_client) -> str:
    r = owner_client.post("/api/v1/admin/invites", json={}, headers={"Idempotency-Key": "inv"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["url"].startswith("https://ledger.example.test/?invite=")
    return body["url"].split("invite=")[1]


def register(app, code, username, password="friend-synthetic-pass"):
    c = TestClient(app, base_url="https://testserver")
    r = c.post("/api/v1/session/register", json={"invite": code, "username": username, "password": password},
               headers={"Idempotency-Key": "r-" + username})
    return c, r


def test_invite_register_login_and_isolation(tmp_path):
    app, s = make(tmp_path)
    owner = login(app, "me", OWNER_PW)
    code = invite(owner)
    friend, r = register(app, code, "Pal.One")
    assert r.status_code == 200
    me = friend.get("/api/v1/me").json()
    assert (me["username"], me["role"], me["isAdmin"], me["aiConsent"], me["bankLimit"], me["canChangePassword"]) == \
        ("pal.one", "member", False, None, 3, True)
    assert register(app, code, "pal.two")[1].status_code == 401                     # 邀请码只能用一次
    assert friend.get("/api/v1/admin/users").status_code == 403                    # 朋友不是管理员
    assert owner.get("/api/v1/me").json()["aiConsent"] is True                      # 本人保持原样：已同意 AI
    login(app, "pal.one", "friend-synthetic-pass")                                  # 朋友能用用户名密码登录
    login(app, "pat", PAT_PW)                                                       # LOGIN_ACCOUNTS 照旧
    with app.state.Session() as db:
        stored = db.scalar(select(m.UserAccount)).password_hash
        assert stored.startswith("scrypt$") and "friend-synthetic-pass" not in stored
    # 朋友读不到本人的数据：各接口都只按自己的 user_id 查
    assert friend.get("/api/v1/reports").json()["reports"] == []


def test_register_validation_and_reserved_names(tmp_path):
    app, s = make(tmp_path)
    owner = login(app, "me", OWNER_PW)
    code = invite(owner)
    assert register(app, code, "pat")[1].status_code == 400                          # 不能和 LOGIN_ACCOUNTS 重名
    assert register(app, code, "ok_name", "short")[1].status_code == 400            # 密码太短
    assert register(app, code, "No Spaces!")[1].status_code == 400
    assert register(app, "not-a-real-invite-code", "someone")[1].status_code == 401
    with app.state.Session() as db:
        inv = db.scalar(select(m.Invite))
        db.execute(m.Invite.__table__.update().values(expires_at=inv.created_at - timedelta(days=1)))
        db.commit()
    assert register(app, code, "late_friend")[1].status_code == 401                 # 过期


def test_member_cap_turns_registration_into_a_request(tmp_path):
    app, s = make(tmp_path, max_members=1)
    owner = login(app, "me", OWNER_PW)
    assert register(app, invite(owner), "first")[1].status_code == 200
    second, r = register(app, invite(owner), "second")
    assert r.status_code == 202 and "名额已满" in r.json()["message"]
    assert second.get("/api/v1/me").status_code == 401                              # 还没开通，不登录
    reqs = owner.get("/api/v1/admin/requests").json()["requests"]
    assert [(q["kind"], q["username"], q["status"]) for q in reqs] == [("join", "second", "pending")]
    assert register(app, invite(owner), "second")[1].status_code == 400             # 申请中的用户名也算占用
    users = owner.get("/api/v1/admin/users").json()
    assert (users["activeMembers"], users["maxMembers"]) == (1, 1)
    done = owner.post(f"/api/v1/admin/requests/{reqs[0]['id']}/approve", json={}, headers={"Idempotency-Key": "a"})
    assert done.status_code == 200 and done.json()["status"] == "approved"
    login(app, "second", "friend-synthetic-pass")                                   # 批准后用原来的密码登录
    with app.state.Session() as db:
        assert db.get(m.AccessRequest, reqs[0]["id"]).password_hash is None        # 批准后不再保留密码哈希


def test_bank_cap_and_bank_request(tmp_path):
    app, s = make(tmp_path)
    owner = login(app, "me", OWNER_PW)
    friend, _ = register(app, invite(owner), "banker")
    uid = friend.get("/api/v1/me").json()["userId"]
    with app.state.Session() as db:
        for i in range(3):
            db.add(m.SourceConnection(id=f"c{i}", user_id=uid, institution="合成银行", source_kind="plaid", status="ready"))
        db.commit()
    r = friend.post("/api/v1/connections/link-token", json={}, headers={"Idempotency-Key": "lt"})
    assert r.status_code == 409 and "最多连 3 家" in r.json()["message"]
    req = friend.post("/api/v1/me/requests", json={"kind": "bank", "note": "还有一张合成信用卡"}, headers={"Idempotency-Key": "b"})
    assert req.status_code == 201 and req.json()["username"] == "banker"
    assert friend.get("/api/v1/me").json()["pendingRequests"] == ["bank"]
    rid = owner.get("/api/v1/admin/requests").json()["requests"][0]["id"]
    owner.post(f"/api/v1/admin/requests/{rid}/approve", json={}, headers={"Idempotency-Key": "ok"})
    assert friend.get("/api/v1/me").json()["bankLimit"] == 4
    with app.state.Session() as db:   # 本人不受限制
        owner_user = db.get(m.User, "owner")
        assert accounts.bank_limit(s, owner_user, db) is None


def test_ai_consent_gates_every_model_call(tmp_path, monkeypatch):
    app, s = make(tmp_path, openai_api_key="test-key", openai_base_url="https://openai.example.test/v1")
    owner = login(app, "me", OWNER_PW)
    friend, _ = register(app, invite(owner), "careful")
    uid = friend.get("/api/v1/me").json()["userId"]
    with app.state.Session() as db:
        assert accounts.ai_allowed(db, uid, s) is False                             # 没选之前不发给 AI
        assert accounts.ai_allowed(db, "owner", s) and accounts.ai_allowed(db, "pat", s)
    chat = friend.post("/api/v1/assistant/messages", json={"messages": [{"role": "user", "content": "你好"}]},
                       headers={"Idempotency-Key": "c"})
    assert chat.status_code == 503 and "AI 已关闭" in chat.json()["message"]
    from finance_api import evidence
    calls = []
    monkeypatch.setattr(evidence, "parse_email", lambda *a, **k: calls.append(1) or {"isOrder": False})
    with app.state.Session() as db:
        out = evidence.ingest(db, uid, {"messageId": "m1", "text": "合成订单"}, s)
        assert out["status"] == "skipped" and calls == []
        db.commit()
    on = friend.post("/api/v1/me/settings", json={"aiConsent": True}, headers={"Idempotency-Key": "s"})
    assert on.json()["aiConsent"] is True
    with app.state.Session() as db:
        out = evidence.ingest(db, uid, {"messageId": "m1", "text": "合成订单"}, s)   # 以前跳过的现在会解析
        assert out["status"] == "not_order" and calls == [1]
    # 朋友写简报不走 DeepSeek；本人照旧
    from finance_api.reports.jobs import report_chain
    from finance_api.reports.llm import OpenAICompatProvider, OpenAIResponsesProvider
    chain = [OpenAIResponsesProvider("https://o.test/v1", "k", "gpt"), OpenAICompatProvider("https://d.test", "k", "ds")]
    with app.state.Session() as db:
        assert [type(p) for p in report_chain(db, uid, s, chain)] == [OpenAIResponsesProvider]
        assert len(report_chain(db, "owner", s, chain)) == 2
        db.add(m.UserSetting(user_id="pat", ai_consent=False))
        db.commit()
        assert report_chain(db, "pat", s, chain) == []                              # 关掉 AI 就只用规则稿


def test_export_delete_disable_and_password(tmp_path):
    app, s = make(tmp_path)
    owner = login(app, "me", OWNER_PW)
    friend, _ = register(app, invite(owner), "leaver")
    uid = friend.get("/api/v1/me").json()["userId"]
    exported = friend.get("/api/v1/me/export")
    assert exported.status_code == 200 and "attachment" in exported.headers["content-disposition"]
    text = json.dumps(exported.json())
    assert '"user"' in text and "token" not in text.lower()
    assert friend.post("/api/v1/me/password", json={"current": "wrong-password", "new": "another-long-pass"},
                       headers={"Idempotency-Key": "p0"}).status_code == 401
    assert friend.post("/api/v1/me/password", json={"current": "friend-synthetic-pass", "new": "another-long-pass"},
                       headers={"Idempotency-Key": "p1"}).status_code == 204
    login(app, "leaver", "another-long-pass")
    assert owner.post("/api/v1/me/password", json={"current": "x", "new": "yyyyyyyyyyyy"},
                      headers={"Idempotency-Key": "p2"}).status_code == 409                # 本人密码在 Vercel 管
    assert owner.post("/api/v1/me/delete", json={"confirm": "删除我的账本"}, headers={"Idempotency-Key": "d0"}).status_code == 403
    # 停用后登录失效
    assert owner.post(f"/api/v1/admin/users/{uid}/disable", json={}, headers={"Idempotency-Key": "x"}).status_code == 204
    assert friend.get("/api/v1/me").status_code == 401
    owner.post(f"/api/v1/admin/users/{uid}/enable", json={}, headers={"Idempotency-Key": "y"})
    friend = login(app, "leaver", "another-long-pass")
    assert friend.post("/api/v1/me/delete", json={"confirm": "不对"}, headers={"Idempotency-Key": "d1"}).status_code == 400
    assert friend.post("/api/v1/me/delete", json={"confirm": "删除我的账本"}, headers={"Idempotency-Key": "d2"}).status_code == 204
    with app.state.Session() as db:
        assert db.get(m.User, uid) is None and db.get(m.UserAccount, uid) is None
        assert db.get(m.User, "owner") is not None
    assert TestClient(app, base_url="https://testserver").post("/api/v1/session/password", json={"username": "leaver", "password": "another-long-pass"},
                                headers={"Idempotency-Key": "z"}).status_code == 401


def test_delete_revokes_bank_connections(tmp_path, monkeypatch):
    app, s = make(tmp_path)
    owner = login(app, "me", OWNER_PW)
    friend, _ = register(app, invite(owner), "plaid_user")
    uid = friend.get("/api/v1/me").json()["userId"]
    with app.state.Session() as db:
        db.add(m.SourceConnection(id="cx", user_id=uid, institution="合成银行", source_kind="plaid", status="ready"))
        db.commit()
    removed = []
    from finance_api import connections
    monkeypatch.setattr(connections, "remove", lambda db, user_id, cid, *a, **k: removed.append(cid) or
                        db.delete(db.get(m.SourceConnection, cid)))
    assert friend.post("/api/v1/me/delete", json={"confirm": "删除我的账本"}, headers={"Idempotency-Key": "d"}).status_code == 204
    assert removed == ["cx"]


def test_invite_list_and_revoke(tmp_path):
    app, s = make(tmp_path)
    owner = login(app, "me", OWNER_PW)
    code = invite(owner)
    listed = owner.get("/api/v1/admin/invites").json()["invites"]
    assert listed[0]["status"] == "open" and code not in json.dumps(listed)        # 列表里没有邀请码
    assert owner.delete(f"/api/v1/admin/invites/{listed[0]['id']}").status_code == 204
    assert register(app, code, "too_late")[1].status_code == 401


def test_admin_sees_percentages_and_bank_budget(tmp_path):
    from datetime import datetime, timezone
    from finance_api import ai_budget
    app, s = make(tmp_path, plaid_item_budget=4)
    owner = login(app, "me", OWNER_PW)
    friend, _ = register(app, invite(owner), "pct")
    uid = friend.get("/api/v1/me").json()["userId"]
    with app.state.Session() as db:
        now = datetime.now(timezone.utc)
        ai_budget.record(db, uid, "chat", 10, now)        # 对话 10/40 = 25%
        ai_budget.record(db, uid, "report", 3, now)       # 简报 3/4 = 75% → 今天取最高
        for i in range(3):
            db.add(m.SourceConnection(id=f"o{i}", user_id="owner", institution="合成银行", source_kind="plaid", status="ready"))
        db.add(m.SourceConnection(id="f0", user_id=uid, institution="合成银行", source_kind="plaid", status="ready"))
        db.commit()
    data = owner.get("/api/v1/admin/users").json()
    row = next(u for u in data["users"] if u["userId"] == uid)
    assert row["aiTodayPercent"] == 75
    assert row["aiToday"]["chat"] == {"used": 10, "limit": 40} and row["aiToday"]["report"] == {"used": 3, "limit": 4}
    assert row["aiMonthPercent"] == round(100 * 13 / (30 * (40 + 30 + 4 + 40)))
    assert (data["banksTotal"], data["bankBudget"]) == (4, 4)
    r = friend.post("/api/v1/connections/link-token", json={}, headers={"Idempotency-Key": "lt"})
    assert r.status_code == 409 and "总名额" in r.json()["message"]               # 总名额满了，朋友被拒
    # 单独给这位朋友设上限：可调高可调低；对你自己的账号无效
    assert owner.post(f"/api/v1/admin/users/{uid}/banks", json={"limit": 5}, headers={"Idempotency-Key": "b1"}).status_code == 204
    assert friend.get("/api/v1/me").json()["bankLimit"] == 5
    owner.post(f"/api/v1/admin/users/{uid}/banks", json={"limit": 1}, headers={"Idempotency-Key": "b2"})
    assert friend.get("/api/v1/me").json()["bankLimit"] == 1
    assert owner.post("/api/v1/admin/users/owner/banks", json={"limit": 5}, headers={"Idempotency-Key": "b3"}).status_code == 404
    assert owner.post(f"/api/v1/admin/users/{uid}/banks", json={"limit": 99}, headers={"Idempotency-Key": "b4"}).status_code == 400


def test_admin_reset_link_sets_a_new_password_once(tmp_path):
    app, s = make(tmp_path)
    owner = login(app, "me", OWNER_PW)
    friend, _ = register(app, invite(owner), "forgetful")
    uid = friend.get("/api/v1/me").json()["userId"]
    assert friend.post(f"/api/v1/admin/users/{uid}/reset-link", json={}, headers={"Idempotency-Key": "x"}).status_code == 403
    first = owner.post(f"/api/v1/admin/users/{uid}/reset-link", json={}, headers={"Idempotency-Key": "r1"}).json()
    second = owner.post(f"/api/v1/admin/users/{uid}/reset-link", json={}, headers={"Idempotency-Key": "r2"}).json()
    code1, code2 = first["url"].split("reset=")[1], second["url"].split("reset=")[1]
    c = TestClient(app, base_url="https://testserver")
    reset = lambda code, key: c.post("/api/v1/session/reset", json={"code": code, "password": "brand-new-password"},
                                     headers={"Idempotency-Key": key})
    assert reset(code1, "a").status_code == 401                                     # 旧链接已作废
    assert reset(code2, "b").status_code == 200 and c.get("/api/v1/me").json()["userId"] == uid
    assert reset(code2, "c").status_code == 401                                     # 只能用一次
    assert friend.get("/api/v1/me").status_code == 401                              # 旧会话失效
    login(app, "forgetful", "brand-new-password")
    assert owner.post("/api/v1/admin/users/owner/reset-link", json={}, headers={"Idempotency-Key": "r3"}).status_code == 404


def test_invites_expire_after_three_days_by_default(tmp_path):
    app, s = make(tmp_path)
    owner = login(app, "me", OWNER_PW)
    invite(owner)
    with app.state.Session() as db:
        inv = db.scalar(select(m.Invite))
        assert (inv.expires_at - inv.created_at) == timedelta(days=3)
