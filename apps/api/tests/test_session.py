"""邮箱登录链接（真实模式，非演示）与无服务器模式。"""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from finance_api.api.app import create_app
from finance_api.config import Settings
from finance_api.db.models import LoginToken
from finance_api.db.session import migrate

OWNER = "me@example.com"


class FakeMailer:
    def __init__(self):
        self.sent = []

    def send_login_link(self, to, url):
        self.sent.append((to, url))


def setup(tmp_path, **overrides):
    url = f"sqlite:///{tmp_path / 's.sqlite'}"
    migrate(url)
    values = dict(database_url=url, app_env="production", owner_user_id="owner", owner_email=OWNER,
                  app_base_url="https://finance.example.test", plaid_env="production")
    values.update(overrides)
    app = create_app(Settings(**values))
    app.state.mailer = FakeMailer()
    return app, TestClient(app)


def link(client, email, key):
    return client.post("/api/v1/session/link", json={"email": email}, headers={"Idempotency-Key": key})


def token_of(app):
    return app.state.mailer.sent[-1][1].split("login_token=")[1]


def test_only_owner_receives_link_and_responses_are_identical(tmp_path):
    app, client = setup(tmp_path)
    a = link(client, "Me@Example.com ", "1")
    b = link(client, "stranger@example.com", "2")
    assert a.status_code == b.status_code == 202 and a.json() == b.json() == {"accepted": True, "expiresInSeconds": 900}
    assert len(app.state.mailer.sent) == 1 and app.state.mailer.sent[0][0] == OWNER
    assert app.state.mailer.sent[0][1].startswith("https://finance.example.test/?login_token=")
    with app.state.Session() as db:  # 库里只有哈希
        assert token_of(app) not in [r.token_hash for r in db.query(LoginToken)]


def test_verify_sets_secure_cookie_single_use_and_logout(tmp_path):
    app, client = setup(tmp_path)
    assert client.get("/api/v1/dashboard").status_code == 401
    link(client, OWNER, "1")
    token = token_of(app)
    r = client.post("/api/v1/session/verify", json={"token": token}, headers={"Idempotency-Key": "v1"})
    assert r.status_code == 200 and r.json()["email"] == OWNER
    cookie = r.headers["set-cookie"]
    for flag in ("finance_session=", "HttpOnly", "Secure", "SameSite=Lax", "Path=/"):
        assert flag in cookie
    session = cookie.split("finance_session=")[1].split(";")[0]
    c = {"finance_session": session}
    assert client.get("/api/v1/session", cookies=c).json()["email"] == OWNER
    assert client.get("/api/v1/dashboard", cookies=c).status_code == 200      # 本人可读（空的初始看板）
    again = client.post("/api/v1/session/verify", json={"token": token}, headers={"Idempotency-Key": "v2"})
    assert again.status_code == 401                                             # 一次性
    out = client.delete("/api/v1/session", cookies=c)
    assert out.status_code == 204 and "Max-Age=0" in out.headers["set-cookie"]
    assert client.get("/api/v1/session", cookies=c).status_code == 401         # 会话已作废


def test_expired_token_and_rate_limit_is_uniform(tmp_path):
    app, client = setup(tmp_path)
    link(client, OWNER, "1")
    token = token_of(app)
    with app.state.Session() as db:
        for row in db.query(LoginToken):
            row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    assert client.post("/api/v1/session/verify", json={"token": token}, headers={"Idempotency-Key": "v"}).status_code == 401
    for i in range(4):
        assert link(client, "stranger@example.com", f"s{i}").status_code == 202
    assert link(client, "stranger@example.com", "s9").status_code == 202        # 第 5 次
    assert link(client, "stranger@example.com", "s10").status_code == 429       # 非本人邮箱同样限频，不能借此判断
    assert link(client, "bad", "x").status_code == 400
    r = client.post("/api/v1/session/link", json={"email": OWNER, "next": "https://evil.example"}, headers={"Idempotency-Key": "n"})
    assert r.status_code == 400


def test_mail_not_configured_is_503_only_for_owner(tmp_path):
    app, client = setup(tmp_path)
    from finance_api.session_service import Mailer
    app.state.mailer = Mailer(None, "x")
    assert link(client, "stranger@example.com", "1").status_code == 202
    assert link(client, OWNER, "2").status_code == 503


def test_serverless_runs_sync_inline(tmp_path):
    from fake_plaid import FakePlaid, ptx
    from finance_api.crypto import generate_key
    app, client = setup(tmp_path, app_env="development", plaid_env="sandbox", plaid_client_id="c", plaid_secret="s",
                        token_encryption_key=generate_key(), serverless=True)
    fake = FakePlaid()
    fake.update_status = "HISTORICAL_UPDATE_COMPLETE"
    fake.push(added=[ptx("t1", 5.00, "2026-03-02")])
    app.state.plaid_client = fake.client()
    link(client, OWNER, "1")
    r = client.post("/api/v1/session/verify", json={"token": token_of(app)}, headers={"Idempotency-Key": "v"})
    c = {"finance_session": r.headers["set-cookie"].split("finance_session=")[1].split(";")[0]}
    body = client.post("/api/v1/connections/exchange", json={"publicToken": "public-sandbox-x"},
                       headers={"Idempotency-Key": "e"}, cookies=c).json()
    job = client.get(f"/api/v1/sync-jobs/{body['job']['id']}", cookies=c).json()
    assert job["status"] == "updated"     # 响应返回前已同步完成，不依赖后台线程
