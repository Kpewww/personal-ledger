"""finance-api 命令行：迁移、导入快照、核账、发会话、启动服务。"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .config import DEMO_SNAPSHOT, DEMO_USER_ID, Settings
from sqlalchemy.exc import OperationalError

from .db.models import LedgerVersion
from .db.session import make_engine, make_sessionmaker, migrate
from .ledger.checks import verify
from .ledger.engine import build_dashboard
from .ledger.model import snapshot_from_dict
from .ledger.rules import Rules, rules_from_settings
from .money import fmt_usd
from .store import ensure_user, latest_version, publish_snapshot


def _session(settings: Settings):
    return make_sessionmaker(make_engine(settings.database_url))()


def _rules(settings: Settings) -> Rules:
    return rules_from_settings(settings)


def import_snapshot(settings: Settings, path: Path, user_id: str, role: str) -> str:
    snapshot = snapshot_from_dict(json.loads(path.read_text(encoding="utf-8")))
    if snapshot.source_mode == "demo" and settings.app_env == "production":
        raise SystemExit("生产环境拒绝导入合成数据。")
    with _session(settings) as db:
        ensure_user(db, user_id, role)
        version, created = publish_snapshot(db, user_id, snapshot, _rules(settings), settings.version_retention)
        db.commit()
        state = "已发布" if created else "已存在（内容一致，未重复发布）"
        print(f"{state}：版本 {version.id}，截止 {version.cutoff}，用户 {user_id}")
        for line in version.checks:
            print(f"  ✓ {line}")
        return version.id


def cmd_reconcile(settings: Settings, path: Path | None) -> None:
    """独立核账：从快照重算并打印关键数字与恒等式；若给出已导入版本，再比对数据库内容。"""
    path = path or DEMO_SNAPSHOT
    snapshot = snapshot_from_dict(json.loads(path.read_text(encoding="utf-8")))
    dashboard, view = build_dashboard(snapshot, _rules(settings))
    checks = verify(dashboard, view)
    w, m, sp = dashboard["week"], dashboard["month"], dashboard["spending"]
    print(f"版本 {snapshot.version}（{snapshot.source_mode}），截止 {snapshot.cutoff} PT，规则 {snapshot.rules_version}")
    print(f"近 7 日 {w['period']['from']}–{w['period']['through']}：分类净额 {fmt_usd(w['categoryNetCents'])}，"
          f"Zelle {fmt_usd(w['zelleSplitCents'])}，净消费 {fmt_usd(w['personalNetCents'])}（{w['coverage']}）")
    print(f"本月 {m['period']['from']}–{m['period']['through']}：分类净额 {fmt_usd(m['categoryNetCents'])}，"
          f"Zelle {fmt_usd(m['zelleSplitCents'])}，净消费 {fmt_usd(m['personalNetCents'])}（{m['coverage']}）")
    for c in sp["categories"]:
        parts = "，".join(f"{r['label']} {fmt_usd(r['netCents'])}" for r in c["breakdown"])
        print(f"  {c['label']} {fmt_usd(c['netCents'])}" + (f"（{parts}）" if parts else ""))
    print(f"饼图分母 {fmt_usd(sp['pieDenominatorCents'])}，负分类 {fmt_usd(sp['negativeCategoryNetCents'])}")
    current = next(s for s in sp["series"] if s["id"] == sp["currentSeriesId"])
    print("本月逐日累计：" + "、".join("—" if p["cumulativeCents"] is None else fmt_usd(p["cumulativeCents"]) for p in current["points"]))
    print(f"未还信用卡 {fmt_usd(dashboard['outstandingCreditCardCents'])}，溢缴 {fmt_usd(dashboard['creditOverpaymentCents'])}，"
          f"资产 {fmt_usd(dashboard['assetsCents'])}，负债 {fmt_usd(dashboard['liabilitiesCents'])}，净资产 {fmt_usd(dashboard['netWorthCents'])}")
    print("逐笔判定：")
    for d in view.decisions:
        amount = fmt_usd(d.amount_cents) if d.kind in ("spend", "refund", "split") else ""
        print(f"  {d.tx_id:<12} {d.kind:<10} {str(d.posted_on or '—'):<10} {d.category or '':<14} {amount:>9}  {d.reason}")
    for line in checks:
        print(f"✓ {line}")
    url = settings.database_url
    if url.startswith("sqlite:///") and not Path(url.removeprefix("sqlite:///")).exists():
        print("（本地数据库不存在，跳过与已导入版本的比对）")
        return
    with _session(settings) as db:
        try:
            stored = db.get(LedgerVersion, snapshot.version)
        except OperationalError:  # 尚未迁移
            stored = None
        if stored is not None:
            same = stored.dashboard == dashboard
            print(("✓ 数据库中的同版本与重算结果逐分一致" if same else "✗ 数据库中的同版本与重算结果不一致"))
            if not same:
                sys.exit(1)


def cmd_reset_demo(settings: Settings) -> None:
    from sqlalchemy import delete
    from .db.models import GeneratedAnswer, IdempotencyRecord, SavedAnalysis, SyncJob
    with _session(settings) as db:
        for model in (SyncJob, IdempotencyRecord, GeneratedAnswer, SavedAnalysis):
            db.execute(delete(model).where(model.user_id == DEMO_USER_ID))
        from .db.models import LoginToken, LoginRequest
        db.execute(delete(LoginToken).where(LoginToken.user_id == DEMO_USER_ID))
        db.execute(delete(LoginRequest))
        from .connections import DEMO_NEW_CONNECTION
        from .db.models import SourceConnection
        db.execute(delete(SourceConnection).where(SourceConnection.id == DEMO_NEW_CONNECTION[0],
                                                  SourceConnection.user_id == DEMO_USER_ID))
        db.commit()
    print("已清除 demo-user 的作业、幂等记录、问答和演示新建的连接")


def _plaid(settings: Settings):
    from .crypto import TokenVault
    from .plaid_service import make_client
    return make_client(settings), TokenVault(settings.token_encryption_key)


def _new_job(SessionMaker, conn_id: str) -> str:
    from .db.models import SourceConnection
    from .services import enqueue_sync
    with SessionMaker() as db:
        job = enqueue_sync(db, db.get(SourceConnection, conn_id), refresh=False)
        db.info.pop("after_commit", None)  # CLI 同步执行，不交给后台执行器
        db.commit()
        return job.id


def _print_status(SessionMaker, user_id: str) -> None:
    from sqlalchemy import func, select
    from .db.models import LedgerVersion, PlaidAccount, SourceConnection, SourceTransaction, SyncCursor
    with SessionMaker() as db:
        conns = db.scalars(select(SourceConnection).where(SourceConnection.user_id == user_id,
                                                          SourceConnection.source_kind == "plaid")).all()
        for c in conns:
            active = db.scalar(select(func.count()).select_from(SourceTransaction).where(
                SourceTransaction.connection_id == c.id, SourceTransaction.removed.is_(False)))
            removed = db.scalar(select(func.count()).select_from(SourceTransaction).where(
                SourceTransaction.connection_id == c.id, SourceTransaction.removed.is_(True)))
            pending = sum(1 for t in db.scalars(select(SourceTransaction).where(
                SourceTransaction.connection_id == c.id, SourceTransaction.removed.is_(False))) if t.payload.get("pending"))
            cursor = db.get(SyncCursor, c.id)
            kinds = sorted(f"{a.type}/{a.subtype}" for a in db.scalars(select(PlaidAccount).where(PlaidAccount.connection_id == c.id)))
            print(f"连接 {c.id}（{c.institution}，{c.plaid_env}）状态 {c.status}，更新状态 {c.transactions_update_status}")
            print(f"  交易 {active} 笔（pending {pending}），已标记删除 {removed}；游标{'已保存' if cursor and cursor.cursor else '无'}，"
                  f"已应用批次 {cursor.applied_batches if cursor else 0}")
            print(f"  账户：{', '.join(kinds) or '无'}")
            print(f"  交易源最近成功更新 {c.transactions_last_successful_update or '未提供'}；App 最近成功读取 {c.app_last_successful_read_at or '未提供'}")
        latest = db.scalars(select(LedgerVersion).where(LedgerVersion.user_id == user_id, LedgerVersion.is_latest)).first()
        if latest:
            d = latest.dashboard
            print(f"最新版本 {latest.id}：截止 {d['cutoff']}，本月净消费 {d['month']['personalNetCents']}（{d['month']['coverage']}），"
                  f"未还信用卡 {d['outstandingCreditCardCents']}，净资产 {d['netWorthCents']}（{d['balanceCoverage']}），待核实 {len(d['issues'])} 项")


def cmd_plaid(settings: Settings, args) -> None:
    from .db.models import SourceConnection
    from .plaid_service import run_job, sandbox_link, wait_until_ready
    SessionMaker = make_sessionmaker(make_engine(settings.database_url))
    if args.cmd == "plaid-sandbox-link":
        client, vault = _plaid(settings)
        with SessionMaker() as db:
            ensure_user(db, args.user, "test")
            conn = sandbox_link(db, client, vault, settings, args.user, args.institution, args.username, args.password)
            db.commit()
            conn_id = conn.id
        print(f"已建立 Sandbox 连接 {conn_id}，开始首次同步")
        print("作业：" + "、".join(wait_until_ready(SessionMaker, settings, lambda: _new_job(SessionMaker, conn_id), client=client)))
        _print_status(SessionMaker, args.user)
    elif args.cmd == "plaid-sync":
        client, _ = _plaid(settings)
        with SessionMaker() as db:
            conn = db.get(SourceConnection, args.connection)
            if conn is None or conn.source_kind != "plaid":
                raise SystemExit("没有该 Plaid 连接")
            user_id = conn.user_id
        status = run_job(SessionMaker, settings, _new_job(SessionMaker, args.connection), client=client, refresh=args.refresh)
        print(f"作业状态 {status}")
        _print_status(SessionMaker, user_id)
    elif args.cmd == "plaid-status":
        _print_status(SessionMaker, args.user)
    elif args.cmd in ("plaid-fire-webhook", "plaid-reset-login"):
        client, vault = _plaid(settings)
        with SessionMaker() as db:
            conn = db.get(SourceConnection, args.connection)
            token = vault.decrypt(conn.access_token_enc)
        if args.cmd == "plaid-fire-webhook":
            client.sandbox_item_fire_webhook(token, "SYNC_UPDATES_AVAILABLE")
            print("已请求 Plaid 触发 SYNC_UPDATES_AVAILABLE（投递到 PLAID_WEBHOOK_URL）")
        else:
            client.sandbox_item_reset_login(token)
            print("已把 Sandbox Item 置为需要重新登录；下一次同步应得到 reauth_required")


def cmd_session(settings: Settings, user_id: str) -> None:
    from .api.auth import COOKIE_NAME, issue_session
    with _session(settings) as db:
        token = issue_session(db, user_id, settings.session_ttl_hours)
        db.commit()
    print(f"Cookie: {COOKIE_NAME}={token}")


def serve(settings: Settings, host: str, port: int) -> None:
    import uvicorn
    from .api.app import create_app
    uvicorn.run(create_app(settings), host=host, port=port, log_level="info")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="finance-api", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="执行数据库迁移")
    p = sub.add_parser("import-snapshot", help="导入并发布一个已核对快照（JSON）")
    p.add_argument("path", type=Path)
    p.add_argument("--user", default=os.environ.get("OWNER_USER_ID") or "owner")
    sub.add_parser("import-demo", help="导入仓库内合成快照（测试用户 demo-user）")
    sub.add_parser("reset-demo", help="清除 demo-user 的作业、幂等记录和问答（契约对测前使用）")
    p = sub.add_parser("reconcile", help="从快照独立重算并打印核账结果")
    p.add_argument("path", type=Path, nargs="?")
    p = sub.add_parser("create-session", help="为用户签发会话 cookie（本地登录）")
    p.add_argument("--user", required=True)
    sub.add_parser("gen-key", help="生成 TOKEN_ENCRYPTION_KEY（只打印，不保存）")
    p = sub.add_parser("plaid-sandbox-link", help="Sandbox：无界面建立 Item（sandbox/public_token/create）并首次同步")
    p.add_argument("--user", default="sandbox-user")
    p.add_argument("--institution", default="ins_109508", help="默认 First Platypus Bank（非 OAuth）")
    p.add_argument("--username", default=None, help="如 user_transactions_dynamic；省略则用 user_good")
    p.add_argument("--password", default=None)
    p = sub.add_parser("plaid-sync", help="对一个 Plaid 连接执行同步")
    p.add_argument("--connection", required=True)
    p.add_argument("--refresh", action="store_true", help="先调用 /transactions/refresh（需已开通）")
    p = sub.add_parser("plaid-status", help="打印用户的 Plaid 连接、计数、游标与最新版本摘要（不含任何 token）")
    p.add_argument("--user", default="sandbox-user")
    for name in ("plaid-fire-webhook", "plaid-reset-login"):
        p = sub.add_parser(name, help="Sandbox：触发 SYNC_UPDATES_AVAILABLE" if name == "plaid-fire-webhook" else "Sandbox：模拟需重新登录")
        p.add_argument("--connection", required=True)
    for name in ("serve", "dev"):
        p = sub.add_parser(name, help="启动 HTTP 服务" if name == "serve" else "迁移 + 导入合成数据 + 以演示模式启动")
        p.add_argument("--host", default="127.0.0.1")
        p.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    if args.cmd == "dev":
        settings = Settings.from_env(demo_mode=True, cookie_secure=False)
    else:
        settings = Settings.from_env()
    if args.cmd == "migrate":
        migrate(settings.database_url)
        print("迁移完成")
    elif args.cmd == "import-snapshot":
        import_snapshot(settings, args.path, args.user, "owner")
    elif args.cmd == "import-demo":
        import_snapshot(settings, DEMO_SNAPSHOT, DEMO_USER_ID, "test")
    elif args.cmd == "gen-key":
        from .crypto import generate_key
        print(generate_key())
    elif args.cmd.startswith("plaid-"):
        cmd_plaid(settings, args)
    elif args.cmd == "reset-demo":
        cmd_reset_demo(settings)
    elif args.cmd == "reconcile":
        cmd_reconcile(settings, args.path)
    elif args.cmd == "create-session":
        cmd_session(settings, args.user)
    elif args.cmd == "serve":
        serve(settings, args.host, args.port)
    elif args.cmd == "dev":
        migrate(settings.database_url)
        import_snapshot(settings, DEMO_SNAPSHOT, DEMO_USER_ID, "test")
        cmd_reset_demo(settings)
        print(f"演示模式 API  http://{args.host}:{args.port}/api/v1 （合成数据，未登录即视为 demo-user）")
        serve(settings, args.host, args.port)



def demo_app():
    """在线演示站用（Vercel 上设 DEMO_BOOTSTRAP=1）：不需要数据库服务，每次冷启动把合成数据导入临时 SQLite。
    只读演示：不连银行、不调模型；生产环境拒绝。"""
    import os
    os.environ.setdefault("DATABASE_URL", "sqlite:////tmp/finance-demo.sqlite")
    settings = Settings.from_env(demo_mode=True)
    if settings.app_env == "production":
        raise RuntimeError("DEMO_BOOTSTRAP 不能用于生产环境。")
    migrate(settings.database_url)
    import_snapshot(settings, DEMO_SNAPSHOT, DEMO_USER_ID, "test")
    cmd_reset_demo(settings)
    from .api.app import create_app
    return create_app(settings)


if __name__ == "__main__":
    main()
