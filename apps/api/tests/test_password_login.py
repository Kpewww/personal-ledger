"""用户名密码登录与多账号隔离（本人 + Pat）。全部为合成账号与合成密码。"""
from dataclasses import replace

from fastapi.testclient import TestClient

from finance_api.api.app import create_app
from finance_api.api.auth import COOKIE_NAME
from finance_api.config import Settings, parse_login_accounts
from finance_api.db.session import migrate
from finance_api.ledger.model import snapshot_from_dict
from finance_api.ledger.rules import Rules, rules_from_settings
from finance_api.store import ensure_user, publish_snapshot

from conftest import make_raw


def spend(day, cents, merchant):
    return {"postedOn": day, "amountCents": cents, "category": "shopping", "channel": "card", "merchant": merchant}

ACCOUNTS = "Owner-Syn:pa:ss:word-1:owner;pat-syn:secret-2:pat"


def prod_app(tmp_path, **extra):
    url = f"sqlite:///{tmp_path / 'p.sqlite'}"
    migrate(url)
    s = Settings(database_url=url, app_env="production", owner_user_id="owner", cookie_secure=False,
                 login_accounts=parse_login_accounts(ACCOUNTS), **extra)
    app = create_app(s)
    with app.state.Session() as db:
        for uid, merchant in (("owner", "合成店甲"), ("pat", "合成店乙")):
            ensure_user(db, uid, "owner")
            raw = make_raw([spend("2026-03-02", 1_000, merchant)])
            raw["version"] = f"test-{uid}"
            publish_snapshot(db, uid, snapshot_from_dict(raw), Rules())
        db.commit()
    return app


def login(client, username, password, key="k"):
    return client.post("/api/v1/session/password", json={"username": username, "password": password},
                       headers={"Idempotency-Key": key})


def test_parse_accounts_allows_colons_in_password():
    assert parse_login_accounts(ACCOUNTS) == (("owner-syn", "pa:ss:word-1", "owner"), ("pat-syn", "secret-2", "pat"))
    assert parse_login_accounts("bad;also:bad") == ()


def test_password_login_sets_cookie_and_isolates_users(tmp_path):
    app = prod_app(tmp_path)
    owner, pat = TestClient(app), TestClient(app)
    r = login(owner, "OWNER-SYN", "pa:ss:word-1")          # 用户名不区分大小写
    assert r.status_code == 200 and r.json()["email"] == "owner-syn"
    cookie = r.headers["set-cookie"]
    assert all(flag in cookie for flag in ("finance_session=", "HttpOnly", "SameSite=lax", "Path=/")) or \
        all(flag in cookie for flag in ("finance_session=", "HttpOnly", "SameSite=Lax", "Path=/"))
    r_pat = login(pat, "pat-syn", "secret-2")
    assert r_pat.status_code == 200
    d_owner = owner.get("/api/v1/dashboard", cookies={COOKIE_NAME: r.cookies[COOKIE_NAME]}).json()
    d_pat = pat.get("/api/v1/dashboard", cookies={COOKIE_NAME: r_pat.cookies[COOKIE_NAME]}).json()
    assert "合成店甲" in str(d_owner) and "合成店乙" not in str(d_owner)
    assert "合成店乙" in str(d_pat) and "合成店甲" not in str(d_pat)


def test_wrong_password_and_unknown_user_look_the_same_then_rate_limit(tmp_path):
    app = prod_app(tmp_path)
    c = TestClient(app)
    a, b = login(c, "owner-syn", "nope", "a"), login(c, "nobody", "pa:ss:word-1", "b")
    assert a.status_code == b.status_code == 401 and a.json() == b.json()
    assert login(c, "pat-syn", "", "c").status_code == 400
    for i in range(4):
        login(c, "owner-syn", "nope", f"x{i}")
    blocked = login(c, "owner-syn", "pa:ss:word-1", "y")    # 已失败 5 次：正确密码也先被限频
    assert blocked.status_code == 429
    assert login(c, "pat-syn", "secret-2", "z").status_code == 200   # 只限这个用户名


def test_unlisted_user_session_is_forbidden_in_production(tmp_path):
    app = prod_app(tmp_path)
    c = TestClient(app)
    from finance_api.api.auth import issue_session
    with app.state.Session() as db:
        ensure_user(db, "stranger", "owner")
        token = issue_session(db, "stranger", 1)
        db.commit()
    assert c.get("/api/v1/dashboard", cookies={COOKIE_NAME: token}).status_code == 403


def test_per_user_overrides_and_no_default_payees(monkeypatch):
    monkeypatch.setenv("REPORT_ADDRESS__PAT", "小姐")
    monkeypatch.setenv("LEDGER_FIXED_PAYEES__PAT", "Syn Landlady=rent")
    monkeypatch.setenv("REPORT_EMAIL__PAT", "Pat@Example.test")
    monkeypatch.setenv("OWNER_USER_ID", "owner")
    monkeypatch.setenv("LEDGER_FIXED_PAYEES", "Syn Owner Payee=rent")
    s = Settings.from_env()
    pat = s.for_user("pat")
    assert (pat.report_address, pat.owner_email) == ("小姐", "pat@example.test")
    assert s.for_user("owner") is s
    owner_rules, pat_rules = rules_from_settings(s), rules_from_settings(pat)
    assert pat_rules.fixed_payees == {"Syn Landlady": "rent"}
    assert set(owner_rules.fixed_payees) - set(pat_rules.fixed_payees)   # 本人的收款人不给 Pat
