from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect

from finance_api.api.app import create_app
from finance_api.config import Settings


def test_cold_start_migrates_only_when_a_request_needs_the_database(tmp_path):
    url = f"sqlite:///{tmp_path / 'lazy.sqlite'}"
    app = create_app(Settings(database_url=url, migrate_on_start=True))
    tables = lambda: inspect(create_engine(url)).get_table_names()
    assert tables() == []                                   # 冷启动本身不碰数据库
    c = TestClient(app)
    assert c.get("/healthz").status_code == 200
    c.get("/")
    c.get("/favicon.ico")
    assert tables() == []                                   # 健康检查、爬虫不唤醒数据库
    c.get("/api/v1/session")
    assert "alembic_version" in tables()                    # 第一个真实请求时迁移一次


def test_migrate_creates_missing_sqlite_directory(tmp_path):
    from finance_api.db.session import migrate
    url = f"sqlite:///{tmp_path / 'fresh-clone' / 'var' / 'finance.sqlite'}"
    migrate(url)                                            # 新克隆没有 var/ 目录也能启动
    assert "alembic_version" in inspect(create_engine(url)).get_table_names()


def test_demo_bootstrap_serves_synthetic_dashboard_without_login(tmp_path, monkeypatch):
    from finance_api.cli import demo_app
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'demo.sqlite'}")
    monkeypatch.delenv("APP_ENV", raising=False)
    c = TestClient(demo_app())
    d = c.get("/api/v1/dashboard")
    assert d.status_code == 200 and d.json()["sourceMode"] == "demo"


def test_demo_bootstrap_refuses_production(tmp_path, monkeypatch):
    import pytest
    from finance_api.cli import demo_app
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'demo.sqlite'}")
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(RuntimeError):
        demo_app()


def test_vercel_entrypoint_has_top_level_app_assignment():
    import re
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert re.search(r"^app = ", src, re.M)                 # Vercel 构建只认顶层赋值，否则部署失败
