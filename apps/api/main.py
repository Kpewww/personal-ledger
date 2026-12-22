"""Vercel Python 入口（FastAPI）。项目根目录设为 apps/api。Vercel 构建时要找到顶层的 `app = ...`。"""
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "src"))


def _make_app():
    if os.environ.get("DEMO_BOOTSTRAP") == "1":   # 在线演示站：合成数据，临时 SQLite
        from finance_api.cli import demo_app
        return demo_app()
    from finance_api.api.app import create_app
    return create_app()


app = _make_app()
