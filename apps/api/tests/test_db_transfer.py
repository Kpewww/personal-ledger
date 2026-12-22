"""少从数据库往外传数据：大列延迟加载；前端看有没有新版本时只比版本号。全部为合成数据。"""
from fastapi.testclient import TestClient
from sqlalchemy import event, inspect

from finance_api.store import latest_version, prune_versions

from test_widget import make_app


def test_latest_version_and_pruning_do_not_read_the_big_columns(tmp_path):
    app, _ = make_app(tmp_path)
    with app.state.Session() as db:
        row = latest_version(db, "owner")
        assert {"dashboard", "subscriptions", "decisions", "checks"} <= inspect(row).unloaded
        assert row.dashboard["cutoff"] == "2026-03-06"          # 用到时才读，只读这一列
        assert {"subscriptions", "decisions", "checks"} <= inspect(row).unloaded

        statements = []
        event.listen(db.get_bind(), "before_cursor_execute", lambda *a: statements.append(a[2]))
        prune_versions(db, "owner", 1)
        selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
        assert selects and not any("decisions" in s or "dashboard" in s for s in selects)


def test_dashboard_answers_304_when_the_version_has_not_changed(tmp_path):
    app, cookies = make_app(tmp_path)
    c = TestClient(app)
    first = c.get("/api/v1/dashboard", cookies=cookies["owner"])
    assert first.status_code == 200
    tag = first.headers["etag"]
    assert tag == f'"{first.json()["version"]}"'

    same = c.get("/api/v1/dashboard", cookies=cookies["owner"], headers={"If-None-Match": tag})
    assert same.status_code == 304 and same.content == b"" and same.headers["etag"] == tag
    assert "no-store" in same.headers["cache-control"]

    other = c.get("/api/v1/dashboard", cookies=cookies["owner"], headers={"If-None-Match": '"older-version"'})
    assert other.status_code == 200 and other.json()["version"] == first.json()["version"]

    # 指定版本读取不受影响；未登录照旧 401
    assert c.get(f"/api/v1/dashboard?version={first.json()['version']}", cookies=cookies["owner"],
                 headers={"If-None-Match": tag}).status_code == 200
    assert c.get("/api/v1/dashboard", headers={"If-None-Match": tag}).status_code == 401
