"""v1 HTTP 接口（contracts/openapi.yaml）。基础读操作从不触发银行刷新。"""
from __future__ import annotations

import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from fastapi import APIRouter, FastAPI, Request
from sqlalchemy import select
from fastapi.responses import JSONResponse, Response

from .. import connections, services
from ..config import DEMO_USER_ID, Settings
from ..db.session import make_engine, make_sessionmaker
from datetime import datetime, timedelta, timezone

from ..db.models import LedgerVersion, LoginRequest, ReportJob
from ..db.models import UserAccount as m_UserAccount
from ..db.models import UserSetting as m_UserSetting
from ..ledger.rules import RULES_VERSION
from ..store import get_version, latest_version, list_reports
from . import errors
from .auth import COOKIE_NAME, resolve_user
from .errors import NO_STORE, ApiError

MAX_BODY = 65536


def ok(body, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def _configure_logging() -> None:
    """应用自己的 INFO 日志（同步、刷新、写稿用时、待核实统计）输出到 stderr，便于在 Vercel 运行日志里查看。
    日志里不写商户名、金额、姓名或账号。"""
    log = logging.getLogger("finance_api")
    if not any(getattr(h, "_finance_api", False) for h in log.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
        handler._finance_api = True  # type: ignore[attr-defined]
        log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False


# 只有这些路径会用到数据库；其余（/、/healthz、favicon、未知路径）不触发迁移
DB_PATH_PREFIXES = ("/api/", "/internal/", "/webhooks/")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    _configure_logging()
    engine = make_engine(settings.database_url)
    Session = make_sessionmaker(engine)
    app = FastAPI(title="个人资产简报 API", version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings, app.state.engine, app.state.Session = settings, engine, Session
    errors.install(app)

    if settings.migrate_on_start:
        # 无服务器部署要在冷启动后迁移（Postgres 上用 advisory lock 串行化）。
        # 但不在启动时做：爬虫、健康检查打到 / 或 /healthz 也会冷启动，
        # 启动时迁移会让它们白白唤醒数据库（Neon 每次唤醒至少计 5 分钟）。
        # 改为第一个真正要用数据库的请求到来时迁移一次。
        import threading
        from starlette.concurrency import run_in_threadpool
        from ..db.session import migrate
        migrated = threading.Event()
        migrate_lock = threading.Lock()

        def migrate_once() -> None:
            with migrate_lock:
                if not migrated.is_set():
                    migrate(settings.database_url)
                    migrated.set()

        @app.middleware("http")
        async def lazy_migrate(request: Request, call_next):
            if not migrated.is_set() and request.url.path.startswith(DB_PATH_PREFIXES):
                await run_in_threadpool(migrate_once)
            return await call_next(request)

    @app.middleware("http")
    async def no_store(request: Request, call_next):
        size = request.headers.get("content-length")
        if size is not None and size.isdigit() and int(size) > MAX_BODY:
            response = errors.error_response(400, "BAD_REQUEST", "请求体过大。")
        else:
            response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "private, no-store"
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sync")
    app.state.executor = executor
    app.state.not_ready_retries, app.state.not_ready_delay = 6, 10.0

    def dispatch(task):
        kind, job_id, refresh = task
        if kind == "report_generate":
            from ..reports import jobs as report_jobs
            from ..reports.llm import providers_from_settings
            provider = app.state.llm_provider if app.state.llm_provider is not None else providers_from_settings(settings)
            run = lambda: report_jobs.generate(Session, settings, job_id, provider=provider, plaid_client=app.state.plaid_client)
            if settings.serverless:
                run()
            else:
                executor.submit(run)
            return
        if kind != "plaid_sync":
            return
        if settings.serverless:
            # 无服务器：响应返回后实例可能被冻结，作业在本请求内执行完；首批未就绪由 webhook 触发下一次同步
            from ..plaid_service import run_job as run_plaid
            run_plaid(Session, settings, job_id, refresh=refresh, client=app.state.plaid_client)
        else:
            executor.submit(run_with_followup, job_id, refresh)

    def run_with_followup(job_id: str, refresh: bool):
        """首批数据未就绪（NOT_READY）时自动隔一段时间再同步，有上限；不依赖 webhook 是否可达。"""
        import time as _time
        from ..db.models import SourceConnection, SyncJob
        from ..plaid_service import run_job as run_plaid
        for attempt in range(app.state.not_ready_retries + 1):
            run_plaid(Session, settings, job_id, refresh=refresh and attempt == 0, client=app.state.plaid_client)
            with Session() as db:
                job = db.get(SyncJob, job_id)
                conn = db.get(SourceConnection, job.connection_id)
                if conn is None or job.status == "failed" or conn.transactions_update_status != "NOT_READY":
                    return
                if attempt == app.state.not_ready_retries:
                    return
            _time.sleep(app.state.not_ready_delay)
            with Session() as db:
                conn = db.get(SourceConnection, conn.id)
                if conn is None:
                    return
                job = services.enqueue_sync(db, conn, refresh=False)
                db.info.pop("after_commit", None)  # 由本线程继续执行
                db.commit()
                job_id = job.id

    app.state.dispatch = dispatch

    try:  # 上次进程遗留的作业已无人执行（库尚未迁移时跳过）。无服务器有多个并发实例，改由超时规则处理
        if settings.serverless:
            raise RuntimeError("skip")
        with Session() as db:
            if services.fail_interrupted_jobs(db):
                db.commit()
    except Exception:
        pass
    app.state.plaid_client = None  # 测试可注入假客户端；为 None 时按配置创建
    app.state.llm_provider = None  # 测试可注入假模型；为 None 时按配置创建（未配置则用规则稿）

    @contextmanager
    def unit(request: Request):
        db = Session()
        try:
            user = resolve_user(request, db, settings)
            yield db, user
            pending = db.info.pop("after_commit", [])
            db.commit()
            for task in pending:
                dispatch(task)
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    async def read_json(request: Request) -> dict:
        raw = await errors.read_limited(request, MAX_BODY)
        if not raw:
            raise ApiError(400, "BAD_REQUEST", "需要有效的 JSON 请求体。")
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ApiError(400, "BAD_REQUEST", "请求数据格式有误。")
        if not isinstance(payload, dict):
            raise ApiError(400, "BAD_REQUEST", "请求体应为 JSON 对象。")
        return payload

    api = APIRouter(prefix="/api/v1")

    @api.get("/dashboard")
    def dashboard(request: Request, version: str | None = None):
        with unit(request) as (db, user):
            # 前端定时看有没有新版本时带 If-None-Match：只查版本号这一小列，没变就回 304，不传看板
            tag = (request.headers.get("if-none-match") or "").removeprefix("W/").strip().strip('"')
            if version is None and tag:
                head = db.execute(select(LedgerVersion.id, LedgerVersion.source_mode, LedgerVersion.rules_version).where(
                    LedgerVersion.user_id == user.id, LedgerVersion.is_latest)).first()
                if head is not None and head.id == tag and not _needs_recompute(db, user.id, head):
                    return Response(status_code=304, headers={**NO_STORE, "ETag": f'"{head.id}"'})
            if version is not None:
                if not version:
                    raise ApiError(400, "BAD_REQUEST", "版本不能为空。")
                row = get_version(db, user.id, version)
                if row is None:
                    raise ApiError(409, "VERSION_EXPIRED", "该数据版本已回收，请重新读取看板和订阅。")
            else:
                row = latest_version(db, user.id)
                if row is not None and _needs_recompute(db, user.id, row):
                    row = _recompute(db, user.id, row)
                if row is None and user.id != DEMO_USER_ID:
                    # 首次使用：发布空的初始看板（无连接、覆盖不可用、金额为 null），让前端能显示“连接银行”
                    from ..ai_labels import rules_for_user
                    from ..plaid_service import publish_connected, utcnow
                    row, _ = publish_connected(db, user.id, settings, rules_for_user(db, user.id, settings), utcnow(),
                                               allow_empty=True, initial=True)
                if row is None:
                    raise ApiError(503, "SOURCE_UNAVAILABLE", "尚无已核账的数据版本。")
            response = ok(row.dashboard)
            response.headers["ETag"] = f'"{row.id}"'
            return response

    def _needs_recompute(db, user_id: str, row) -> bool:
        """记账逻辑升级了，或者收到过新的订单邮件还没合并进看板。"""
        if row.source_mode != "connected":
            return False
        if row.rules_version != RULES_VERSION:
            return True
        setting = db.get(m_UserSetting, user_id)
        return bool(setting and setting.evidence_pending)

    def _clear_evidence_pending(db, user_id: str) -> None:
        setting = db.get(m_UserSetting, user_id)
        if setting is not None and setting.evidence_pending:
            setting.evidence_pending = False

    def _recompute(db, user_id: str, row):
        """记账逻辑升级（RULES_VERSION 变了）后，第一次读取看板时用同一份数据按新逻辑重算一次。
        不用等下次同步；重算失败就照旧返回原版本。"""
        from ..ai_labels import rules_for_user
        from ..plaid_service import publish_connected, utcnow
        try:
            with db.begin_nested():
                fresh, _ = publish_connected(db, user_id, settings, rules_for_user(db, user_id, settings), utcnow())
            _clear_evidence_pending(db, user_id)
            return fresh or row
        except Exception:  # noqa: BLE001 — 重算只是锦上添花，不能让看板读不出来
            logging.getLogger("finance_api").exception("看板按新逻辑重算失败，返回原版本")
            return row

    @api.get("/subscriptions")
    def subscriptions(request: Request, version: str | None = None):
        with unit(request) as (db, user):
            if not version:
                raise ApiError(400, "BAD_REQUEST", "需要指定数据版本。")
            row = get_version(db, user.id, version)
            if row is None:
                raise ApiError(409, "VERSION_EXPIRED", "该数据版本已回收，请重新读取看板和订阅。")
            return ok(row.subscriptions)

    @api.post("/assistant/messages")
    async def assistant_messages(request: Request):
        from .. import assistant
        from ..ai_labels import rules_for_user
        from ..plaid_service import publish_connected, utcnow
        payload = await read_json(request)
        with unit(request) as (db, user):
            key = request.headers.get("Idempotency-Key")
            if not key or len(key) > 128:
                raise ApiError(400, "BAD_REQUEST", "需要 1–128 字符的 Idempotency-Key。")
            messages = assistant.validate(payload)
            now = utcnow()
            current = latest_version(db, user.id)
            result = assistant.chat(db, user.id, settings, messages, current.dashboard if current else None,
                                    current.subscriptions if current else None, now)
            if result["actions"]:
                row, _ = publish_connected(db, user.id, settings, rules_for_user(db, user.id, settings), now)
                current = row or latest_version(db, user.id)
            return ok({**result, "version": current.id if current is not None else None})

    @api.post("/subscriptions/marks")
    async def subscription_mark(request: Request):
        from .. import subscription_marks
        from ..ai_labels import rules_for_user
        from ..plaid_service import publish_connected, utcnow
        payload = await read_json(request)
        with unit(request) as (db, user):
            key = request.headers.get("Idempotency-Key")
            if not key or len(key) > 128:
                raise ApiError(400, "BAD_REQUEST", "需要 1–128 字符的 Idempotency-Key。")
            now = utcnow()
            mark = subscription_marks.save_mark(db, user.id, payload, now)
            row, _ = publish_connected(db, user.id, settings, rules_for_user(db, user.id, settings), now)
            current = row or latest_version(db, user.id)
            return ok({"mark": mark, "version": current.id if current is not None else None})

    @api.delete("/subscriptions/marks/{key}")
    def subscription_unmark(request: Request, key: str):
        from .. import subscription_marks
        from ..ai_labels import rules_for_user
        from ..plaid_service import publish_connected, utcnow
        with unit(request) as (db, user):
            subscription_marks.clear_mark(db, user.id, key)
            publish_connected(db, user.id, settings, rules_for_user(db, user.id, settings), utcnow())
            return Response(status_code=204, headers=NO_STORE)

    @api.get("/reports")
    def reports(request: Request):
        with unit(request) as (db, user):
            return ok({"reports": [r.body["header"] for r in list_reports(db, user.id)]})

    @api.get("/reports/{report_id}")
    def report(request: Request, report_id: str):
        with unit(request) as (db, user):
            for r in list_reports(db, user.id):
                if r.id == report_id:
                    return ok(r.body)
            raise ApiError(404, "NOT_FOUND", "没有该报告。")

    from ..reports import jobs as report_jobs

    def now_utc():
        from datetime import datetime, timezone
        return datetime.now(timezone.utc)

    @api.get("/report-jobs")
    def list_report_jobs(request: Request):
        with unit(request) as (db, user):
            if settings.demo_mode and user.id == DEMO_USER_ID:
                today = report_jobs.demo_today(db, user.id)  # 演示实例：周期落在合成数据里
                if today is not None:
                    report_jobs.ensure_plans(db, user.id, today, settings)
            return ok({"jobs": report_jobs.list_jobs(db, user.id, now_utc())})

    @api.post("/report-jobs")
    async def quick_report_job(request: Request):
        payload = await read_json(request)
        with unit(request) as (db, user):
            def handler():
                if set(payload) != {"range"}:
                    raise ApiError(400, "BAD_REQUEST", "只接受 range（last7 或 month_to_date）。")
                return 202, report_jobs.create_quick(db, user.id, payload["range"], settings, now_utc())
            status, body = services.idempotent(db, user.id, "POST /report-jobs", request.headers.get("Idempotency-Key"),
                                               payload, handler)
            return ok(body, status)

    @api.get("/report-jobs/{job_id}")
    def get_report_job(request: Request, job_id: str):
        with unit(request) as (db, user):
            return ok(report_jobs.job_api(report_jobs.get_owned(db, user.id, job_id, now_utc())))

    async def job_action(request: Request, job_id: str, action: str):
        payload = await read_json(request)
        with unit(request) as (db, user):
            def handler():
                if payload:
                    raise ApiError(400, "BAD_REQUEST", "放行与验收不接受参数，请传空对象。")
                if action == "authorize":
                    return 202, report_jobs.authorize(db, user.id, job_id, now_utc())
                return 200, report_jobs.approve(db, user.id, job_id, now_utc())
            status, body = services.idempotent(db, user.id, f"POST /report-jobs/{job_id}/{action}",
                                               request.headers.get("Idempotency-Key"), payload, handler)
            return ok(body, status)

    @api.post("/report-jobs/{job_id}/authorize")
    async def authorize_report_job(request: Request, job_id: str):
        return await job_action(request, job_id, "authorize")

    @api.post("/report-jobs/{job_id}/approve")
    async def approve_report_job(request: Request, job_id: str):
        return await job_action(request, job_id, "approve")

    @api.post("/sync-jobs")
    async def sync(request: Request):
        payload = await read_json(request)
        with unit(request) as (db, user):
            def handler():
                cid = payload.get("connectionId")
                if not isinstance(cid, str) or not cid:
                    raise ApiError(400, "BAD_REQUEST", "需要 connectionId。")
                if set(payload) - {"connectionId", "mode"}:
                    raise ApiError(400, "BAD_REQUEST", "只接受 connectionId 和 mode。")
                return 202, services.request_sync(db, user.id, cid, settings.sync_jobs_per_hour,
                                                  mode=payload.get("mode", "refresh"),
                                                  refresh_daily_limit=settings.plaid_refresh_daily_limit)
            status, body = services.idempotent(db, user.id, "POST /sync-jobs", request.headers.get("Idempotency-Key"), payload, handler)
            return ok(body, status)

    @api.get("/sync-jobs/{job_id}")
    def sync_job(request: Request, job_id: str):
        with unit(request) as (db, user):
            return ok(services.get_job(db, user.id, job_id))

    @api.post("/analysis/ask")
    async def ask(request: Request):
        payload = await read_json(request)
        with unit(request) as (db, user):
            if settings.demo_mode and request.headers.get("X-Demo-Scenario") == "ai-unavailable":
                raise ApiError(503, "AI_UNAVAILABLE", "问答入口暂不可用。")
            report_ids = {r.id for r in list_reports(db, user.id)}
            status, body = services.idempotent(
                db, user.id, "POST /analysis/ask", request.headers.get("Idempotency-Key"), payload,
                lambda: (200, services.ask(db, user.id, payload, report_ids)))
            return ok(body, status)

    def link_guard(request: Request):
        if settings.demo_mode and request.headers.get("X-Demo-Scenario") == "link-unavailable":
            raise ApiError(503, "SOURCE_UNAVAILABLE", "暂不能连接银行。")

    @api.post("/connections/link-token")
    async def connection_link_token(request: Request):
        payload = await read_json(request)
        with unit(request) as (db, user):
            link_guard(request)
            status, body = services.idempotent(
                db, user.id, "POST /connections/link-token", request.headers.get("Idempotency-Key"), payload,
                lambda: (201, connections.link_token(db, user.id, payload, settings, app.state.plaid_client)))
            return ok(body, status)

    @api.post("/connections/exchange")
    async def connection_exchange(request: Request):
        payload = await read_json(request)
        with unit(request) as (db, user):
            link_guard(request)
            status, body = services.idempotent(
                db, user.id, "POST /connections/exchange", request.headers.get("Idempotency-Key"), payload,
                lambda: (202, connections.complete(db, user.id, payload, settings, app.state.plaid_client)))
            return ok(body, status)

    @api.delete("/connections/{connection_id}")
    def connection_delete(request: Request, connection_id: str):
        with unit(request) as (db, user):
            link_guard(request)
            connections.remove(db, user.id, connection_id, settings, app.state.plaid_client)
            return Response(status_code=204, headers=NO_STORE)

    from .. import session_service
    app.state.mailer = session_service.Mailer(settings.resend_api_key, settings.mail_from)

    def set_session_cookie(response, token: str | None):
        """与契约一致：HttpOnly; Secure; SameSite=Lax; Path=/。Secure 始终设置（浏览器视 localhost 为安全上下文）。"""
        value, age = (token, settings.session_ttl_hours * 3600) if token else ("", 0)
        response.headers.append("Set-Cookie", f"{COOKIE_NAME}={value}; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age={age}")

    @api.post("/session/link")
    async def session_link(request: Request):
        payload = await read_json(request)
        db = Session()
        try:
            key = request.headers.get("Idempotency-Key")
            if not key or len(key) > 128:
                raise ApiError(400, "BAD_REQUEST", "需要 1–128 字符的 Idempotency-Key。")
            body = session_service.request_link(db, payload, settings, app.state.mailer)
            db.commit()
            return ok(body, 202)
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @api.post("/session/verify")
    async def session_verify(request: Request):
        payload = await read_json(request)
        db = Session()
        try:
            key = request.headers.get("Idempotency-Key")
            if not key or len(key) > 128:
                raise ApiError(400, "BAD_REQUEST", "需要 1–128 字符的 Idempotency-Key。")
            body, token = session_service.verify(db, payload, settings)
            db.commit()
            response = ok(body, 200)
            set_session_cookie(response, token)
            return response
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @api.post("/session/password")
    async def session_password(request: Request):
        payload = await read_json(request)
        db = Session()
        try:
            key = request.headers.get("Idempotency-Key")
            if not key or len(key) > 128:
                raise ApiError(400, "BAD_REQUEST", "需要 1–128 字符的 Idempotency-Key。")
            try:
                body, token = session_service.password_login(db, payload, settings)
            except ApiError as error:
                if error.status in (401, 429):
                    db.commit()   # 失败的尝试也要记下，用于限频
                raise
            db.commit()
            response = ok(body, 200)
            set_session_cookie(response, token)
            return response
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def need_key(request: Request) -> None:
        key = request.headers.get("Idempotency-Key")
        if not key or len(key) > 128:
            raise ApiError(400, "BAD_REQUEST", "需要 1–128 字符的 Idempotency-Key。")

    @api.post("/session/register")
    async def session_register(request: Request):
        """凭管理员给的邀请链接注册朋友账号，成功后直接登录。"""
        from .. import accounts
        from .auth import issue_session
        payload = await read_json(request)
        db = Session()
        try:
            need_key(request)
            from sqlalchemy import func, select
            from ..session_service import PASSWORD_ATTEMPTS_GLOBAL
            recent = db.scalar(select(func.count()).select_from(LoginRequest).where(
                LoginRequest.email_hash.like("pw:%"), LoginRequest.at >= datetime.now(timezone.utc) - timedelta(hours=1)))
            if recent >= PASSWORD_ATTEMPTS_GLOBAL:
                raise ApiError(429, "RATE_LIMITED", "尝试太多次，请稍后再试。")
            try:
                kind, ident = accounts.register(db, payload, settings)
            except ApiError as error:
                if error.status == 401:
                    db.add(LoginRequest(email_hash="pw:register", at=datetime.now(timezone.utc)))
                    db.commit()   # 无效邀请也计入全站登录限频
                raise
            if kind == "request":
                db.commit()
                notify_admin("有朋友申请加入账本", f"用户名 {payload['username'].strip().lower()} 用邀请链接注册时，"
                             f"朋友名额已满（{settings.max_members} 位）。请到账本网站的管理员面板批准或拒绝。")
                return ok({"status": "pending", "message": "朋友名额已满，已把你的申请发给管理员。"
                           "批准后就能用刚才的用户名和密码登录。"}, 202)
            user_id = ident
            token = issue_session(db, user_id, settings.session_ttl_hours)
            db.commit()
            expires = datetime.now(timezone.utc) + timedelta(hours=settings.session_ttl_hours)
            response = ok({"email": payload["username"].strip().lower(),
                           "expiresAt": expires.isoformat().replace("+00:00", "Z")}, 200)
            set_session_cookie(response, token)
            return response
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @api.post("/session/reset")
    async def session_reset(request: Request):
        """凭管理员给的重置链接设新密码，成功后直接登录（旧会话全部失效）。"""
        from .. import accounts
        from .auth import issue_session
        from sqlalchemy import func, select
        from ..session_service import PASSWORD_ATTEMPTS_GLOBAL
        payload = await read_json(request)
        db = Session()
        try:
            need_key(request)
            recent = db.scalar(select(func.count()).select_from(LoginRequest).where(
                LoginRequest.email_hash.like("pw:%"), LoginRequest.at >= datetime.now(timezone.utc) - timedelta(hours=1)))
            if recent >= PASSWORD_ATTEMPTS_GLOBAL:
                raise ApiError(429, "RATE_LIMITED", "尝试太多次，请稍后再试。")
            try:
                user_id = accounts.reset_password(db, payload)
            except ApiError as error:
                if error.status == 401:
                    db.add(LoginRequest(email_hash="pw:reset", at=datetime.now(timezone.utc)))
                    db.commit()
                raise
            token = issue_session(db, user_id, settings.session_ttl_hours)
            username = db.get(m_UserAccount, user_id).username
            db.commit()
            expires = datetime.now(timezone.utc) + timedelta(hours=settings.session_ttl_hours)
            response = ok({"email": username, "expiresAt": expires.isoformat().replace("+00:00", "Z")}, 200)
            set_session_cookie(response, token)
            return response
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @api.get("/me")
    def me_get(request: Request):
        from .. import accounts
        with unit(request) as (db, user):
            return ok(accounts.me(db, user, settings))

    @api.post("/me/settings")
    async def me_settings(request: Request):
        from .. import accounts
        payload = await read_json(request)
        with unit(request) as (db, user):
            need_key(request)
            return ok(accounts.update_settings(db, user, payload, settings))

    @api.post("/me/password")
    async def me_password(request: Request):
        from .. import accounts
        payload = await read_json(request)
        with unit(request) as (db, user):
            need_key(request)
            accounts.change_password(db, user, payload)
            return Response(status_code=204, headers=NO_STORE)

    @api.get("/me/export")
    def me_export(request: Request):
        from .. import accounts
        with unit(request) as (db, user):
            body = accounts.export(db, user, settings)
            return JSONResponse(body, headers={**NO_STORE, "Content-Disposition": 'attachment; filename="ledger-export.json"'})

    @api.post("/me/delete")
    async def me_delete(request: Request):
        from .. import accounts
        payload = await read_json(request)
        with unit(request) as (db, user):
            need_key(request)
            accounts.delete_me(db, user, payload, settings, app.state.plaid_client)
            response = Response(status_code=204, headers=NO_STORE)
            response.delete_cookie(COOKIE_NAME, path="/")
            return response

    def notify_admin(subject: str, text: str) -> None:
        """有申请时给管理员发邮件（尽力而为；邮件没配好时只记日志，申请照样在管理员面板里）。"""
        if settings.owner_email and not app.state.mailer.send(settings.owner_email, "个人账本：" + subject, text):
            logging.getLogger("finance_api.accounts").info("申请通知邮件未发出，请到管理员面板查看")

    @api.post("/me/requests")
    async def me_request(request: Request):
        from .. import accounts
        payload = await read_json(request)
        with unit(request) as (db, user):
            need_key(request)
            existing = len(accounts.me(db, user, settings)["pendingRequests"])
            body = accounts.create_request(db, user, payload, settings)
            if len(accounts.me(db, user, settings)["pendingRequests"]) > existing:
                notify_admin("有朋友申请多连一家银行", f"{body['username']} 已经连满银行，申请多一家。"
                             + (f"备注：{body['note']}" if body.get("note") else "") + "请到管理员面板处理。")
            return ok(body, 201)

    @api.get("/admin/requests")
    def admin_requests(request: Request):
        from .. import accounts
        with unit(request) as (db, user):
            admin_only(user)
            return ok(accounts.list_requests(db))

    @api.post("/admin/requests/{request_id}/{action}")
    async def admin_request_decide(request: Request, request_id: str, action: str):
        from .. import accounts
        payload = await read_json(request)
        with unit(request) as (db, user):
            admin_only(user)
            need_key(request)
            if action not in ("approve", "reject") or payload != {}:
                raise ApiError(400, "BAD_REQUEST", "action 只能是 approve 或 reject，请求体为空对象。")
            return ok(accounts.decide_request(db, user.id, request_id, action == "approve"))

    def admin_only(user) -> None:
        from .. import accounts
        if not accounts.is_admin(settings, user.id):
            raise ApiError(403, "FORBIDDEN", "只有管理员可以操作。")

    @api.post("/admin/invites")
    async def admin_invite_create(request: Request):
        from .. import accounts
        payload = await read_json(request)
        with unit(request) as (db, user):
            admin_only(user)
            need_key(request)
            if payload != {}:
                raise ApiError(400, "BAD_REQUEST", "请求体必须是空对象。")
            return ok(accounts.create_invite(db, user.id, settings), 201)

    @api.get("/admin/invites")
    def admin_invite_list(request: Request):
        from .. import accounts
        with unit(request) as (db, user):
            admin_only(user)
            return ok(accounts.list_invites(db))

    @api.delete("/admin/invites/{invite_id}")
    def admin_invite_revoke(request: Request, invite_id: str):
        from .. import accounts
        with unit(request) as (db, user):
            admin_only(user)
            accounts.revoke_invite(db, user.id, invite_id)
            return Response(status_code=204, headers=NO_STORE)

    @api.get("/admin/users")
    def admin_users(request: Request):
        from .. import accounts
        with unit(request) as (db, user):
            admin_only(user)
            return ok(accounts.list_users(db, settings))

    @api.post("/admin/users/{user_id}/{action}")
    async def admin_user_toggle(request: Request, user_id: str, action: str):
        from .. import accounts
        payload = await read_json(request)
        with unit(request) as (db, user):
            admin_only(user)
            need_key(request)
            if action == "banks":
                accounts.set_bank_limit(db, user.id, user_id, payload, settings)
                return Response(status_code=204, headers=NO_STORE)
            if action == "reset-link":
                if payload != {}:
                    raise ApiError(400, "BAD_REQUEST", "请求体必须是空对象。")
                return ok(accounts.create_reset_link(db, user.id, user_id, settings), 201)
            if action not in ("disable", "enable") or payload != {}:
                raise ApiError(400, "BAD_REQUEST", "action 只能是 disable、enable、banks 或 reset-link。")
            accounts.set_disabled(db, user.id, user_id, action == "disable")
            return Response(status_code=204, headers=NO_STORE)

    def evidence_endpoint(request: Request) -> str:
        """脚本推送地址：优先 PUBLIC_API_URL，其次 Plaid webhook 地址的域名，最后用本次请求的地址。"""
        from urllib.parse import urlsplit
        base = settings.public_api_url
        if not base and settings.plaid_webhook_url:
            parts = urlsplit(settings.plaid_webhook_url)
            base = f"{parts.scheme}://{parts.netloc}"
        base = (base or str(request.base_url)).rstrip("/")
        return base + "/internal/evidence/emails"

    @api.get("/evidence/token")
    def evidence_token_get(request: Request):
        from .. import evidence
        with unit(request) as (db, user):
            return ok(evidence.token_status(db, user.id))

    @api.post("/evidence/token")
    async def evidence_token_post(request: Request):
        from .. import evidence
        payload = await read_json(request)
        with unit(request) as (db, user):
            key = request.headers.get("Idempotency-Key")
            if not key or len(key) > 128:
                raise ApiError(400, "BAD_REQUEST", "需要 1–128 字符的 Idempotency-Key。")
            if payload != {}:
                raise ApiError(400, "BAD_REQUEST", "请求体必须是空对象。")
            # 响应里有令牌原文，所以不进幂等缓存；重复提交会再生成一次（旧的失效）
            return ok(evidence.issue_token(db, user.id, evidence_endpoint(request)), 201)

    @api.delete("/evidence/token")
    def evidence_token_delete(request: Request):
        from .. import evidence
        with unit(request) as (db, user):
            evidence.revoke_token(db, user.id)
        return Response(status_code=204, headers=NO_STORE)

    @api.get("/widget/token")
    def widget_token_get(request: Request):
        from .. import widget
        with unit(request) as (db, user):
            return ok(widget.token_status(db, user.id))

    @api.post("/widget/token")
    async def widget_token_post(request: Request):
        from .. import widget
        payload = await read_json(request)
        with unit(request) as (db, user):
            key = request.headers.get("Idempotency-Key")
            if not key or len(key) > 128:
                raise ApiError(400, "BAD_REQUEST", "需要 1–128 字符的 Idempotency-Key。")
            if payload != {}:
                raise ApiError(400, "BAD_REQUEST", "请求体必须是空对象。")
            endpoint = evidence_endpoint(request).removesuffix("/internal/evidence/emails") + "/internal/widget/summary"
            # 响应里有令牌原文，所以不进幂等缓存；重复提交会再生成一次（旧的失效）
            return ok(widget.issue_token(db, user.id, endpoint), 201)

    @api.delete("/widget/token")
    def widget_token_delete(request: Request):
        from .. import widget
        with unit(request) as (db, user):
            widget.revoke_token(db, user.id)
        return Response(status_code=204, headers=NO_STORE)

    @api.get("/session")
    def session_get(request: Request):
        with unit(request) as (db, user):
            return ok(session_service.session_info(db, user, request.cookies.get(COOKIE_NAME), settings))

    @api.delete("/session")
    def session_delete(request: Request):
        with Session() as db:
            session_service.end(db, request.cookies.get(COOKIE_NAME))
            db.commit()
        response = Response(status_code=204, headers=NO_STORE)
        set_session_cookie(response, None)
        return response

    @api.get("/analyses")
    def analyses(request: Request):
        with unit(request) as (db, user):
            return ok({"analyses": services.list_saved(db, user.id)})

    @api.post("/analyses")
    async def save(request: Request):
        payload = await read_json(request)
        with unit(request) as (db, user):
            status, body = services.idempotent(
                db, user.id, "POST /analyses", request.headers.get("Idempotency-Key"), payload,
                lambda: (201, services.save_analysis(db, user.id, payload)))
            return ok(body, status)

    @api.get("/analyses/{analysis_id}")
    def analysis(request: Request, analysis_id: str):
        with unit(request) as (db, user):
            return ok(services.get_saved(db, user.id, analysis_id))

    @api.delete("/analyses/{analysis_id}")
    def delete_analysis(request: Request, analysis_id: str):
        with unit(request) as (db, user):
            services.delete_saved(db, user.id, analysis_id)
            return Response(status_code=204, headers=NO_STORE)

    app.include_router(api)
    from .plaid_routes import build_router
    app.include_router(build_router(app))

    @app.get("/internal/cron/reports")
    def cron_reports(request: Request):
        """Vercel Cron 每日调用：只为到期周期创建 Plan，不读新交易、不调模型；可重复调用。"""
        import hmac
        from ..reports.periods import pt_today
        expected = f"Bearer {settings.cron_secret}" if settings.cron_secret else None
        given = request.headers.get("authorization") or ""
        if expected is None or not hmac.compare_digest(given.encode(), expected.encode()):
            return errors.error_response(401, "UNAUTHENTICATED", "定时任务凭据无效。")
        with Session() as db:
            today = pt_today(now_utc())
            created, auto = [], []
            users = report_jobs.scheduled_users(db, settings)
            for user_id in users:
                created += [j.id for j in report_jobs.ensure_plans(db, user_id, today, settings)]
            # 每天把还没合并的订单邮件证据合并进看板一次（没人打开网站时也会更新）
            for setting in db.scalars(select(m_UserSetting).where(m_UserSetting.evidence_pending.is_(True))).all():
                row = latest_version(db, setting.user_id)
                if row is not None:
                    _recompute(db, setting.user_id, row)
                else:
                    setting.evidence_pending = False
            if settings.report_auto_generate:
                for user_id in users:
                    job = report_jobs.next_auto_job(db, user_id)
                    if job is not None:
                        report_jobs.auto_authorize(db, job, now_utc())
                        auto.append(job.id)
            db.commit()
        emailed = 0
        if auto:
            from ..reports.llm import providers_from_settings
            provider = app.state.llm_provider if app.state.llm_provider is not None else providers_from_settings(settings)
            for job_id in auto:
                status = report_jobs.generate(Session, settings, job_id, provider=provider,
                                              plaid_client=app.state.plaid_client)
                if status != "draft":
                    continue
                with Session() as db:
                    job = db.get(ReportJob, job_id)
                    to = settings.for_user(job.user_id).owner_email
                    if not to:
                        continue
                    subject, text = report_jobs.email_text(job, settings.app_base_url)
                    sent = app.state.mailer.send(to, subject, text)
                    report_jobs._audit(db, db.get(ReportJob, job_id).user_id, "report.emailed", job=job_id, sent=sent)
                    db.commit()
                emailed += sent
        return JSONResponse({"created": len(created), "generated": len(auto), "emailed": emailed}, headers=NO_STORE)

    @app.post("/internal/evidence/emails")
    async def evidence_email(request: Request):
        """Google Apps Script 推送一封订单邮件（纯文本）。解析出结构化证据并记下“待重算”，之后合并重算看板。不在前端契约内。"""
        from .. import evidence
        with Session() as db:
            try:
                user_id = evidence.user_for_token(settings, request.headers.get("authorization"), db)
                db.commit()
            except ApiError as error:
                return errors.error_response(error.status, error.code, str(error))
        payload = await read_json(request)
        with Session() as db:
            try:
                result = evidence.ingest(db, user_id, payload, settings)
                if result["status"] == "parsed" and not result.get("duplicate"):
                    # 不在这里重算：每封邮件都把全部交易读一遍太费数据库流量。
                    # 只记标记，下次读看板、小组件读摘要或每日定时任务时合并重算一次
                    setting = db.get(m_UserSetting, user_id) or m_UserSetting(user_id=user_id, extra_banks=0)
                    setting.evidence_pending = True
                    db.add(setting)
                db.commit()
            except ApiError as error:
                db.rollback()
                return errors.error_response(error.status, error.code, str(error))
        return JSONResponse(result, headers=NO_STORE)

    @app.get("/internal/widget/summary")
    def widget_summary(request: Request):
        """手机小组件的定时任务用只读令牌读一份很小的看板摘要。不在前端契约内（见 contracts/README.md）。"""
        from .. import widget
        from ..plaid_service import utcnow
        with Session() as db:
            try:
                user_id = widget.user_for_token(request.headers.get("authorization"), db)
                row = latest_version(db, user_id)
                if row is not None and _needs_recompute(db, user_id, row):
                    row = _recompute(db, user_id, row)
                if row is None:
                    raise ApiError(503, "SOURCE_UNAVAILABLE", "尚无已核账的数据版本。")
                result = widget.summary(row.dashboard, utcnow())
                db.commit()
            except ApiError as error:
                db.rollback()
                return errors.error_response(error.status, error.code, str(error))
        return JSONResponse(result, headers=NO_STORE)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    return app
