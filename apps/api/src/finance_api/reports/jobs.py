"""报告作业状态机：Plan 待放行 → 生成中 → 草稿 / 核账失败 → 验收冻结（project-plan.md L57）。

- 定时任务只创建 Plan，不读新交易、不调模型。
- 放行（authorize）后才同步银行、按期末重算看板、核账、生成提示与简报。
- 验收（approve）把草稿冻结为不可变报告；同一期再次验收得到新修订号和新 ID，旧报告不变。
- 每一步写审计日志；重试不能绕过验收。
"""
from __future__ import annotations

import hashlib
import logging
import time
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..api.errors import ApiError
from ..config import Settings
from ..db.models import AuditLog, FrozenReport, LedgerVersion, ReportJob, SourceConnection
from ..ledger.checks import ReconciliationError, verify
from ..ledger.engine import LedgerView, build_dashboard
from ..ledger.rules import Rules, rules_from_settings
from ..ledger.subscriptions import build_subscriptions
from ..store import latest_version
from .. import ai_budget
from ..ai_labels import rules_for_user
from .alerts import AlertRules, build_alerts
from .brief import BriefInvalid, build_facts, previous_period, render, rules_draft
from .llm import LlmUnavailable, OpenAIResponsesProvider, Provider
from .periods import Period, due_periods, is_full_month, pt_today
from .source import SourceGap, has_plaid, load_snapshot

logger = logging.getLogger("finance_api.reports")
STALE_AFTER = timedelta(minutes=10)
AUTHORIZABLE = ("plan_pending", "draft", "check_failed", "frozen")


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _iso(value: datetime) -> str:
    return _utc(value).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def period_of(job: ReportJob) -> Period:
    return Period(job.kind, job.period_from, job.period_through)


def job_api(job: ReportJob) -> dict:
    return {"id": job.id, "kind": job.kind, "period": period_of(job).api(), "status": job.status, "plan": job.plan,
            "draft": job.draft, "reportId": job.report_id, "message": job.message,
            "createdAt": _iso(job.created_at), "updatedAt": _iso(job.updated_at)}


def _audit(db: Session, user_id: str, action: str, **detail) -> None:
    db.add(AuditLog(user_id=user_id, action=action, detail=detail))


def _expire_stale(db: Session, job: ReportJob, now: datetime) -> None:
    if job.status == "generating" and now - _utc(job.updated_at) > STALE_AFTER:
        job.status, job.message = "check_failed", "生成超时未完成，可以重新放行。"
        _audit(db, job.user_id, "report.stale", job=job.id)
        db.flush()


# ---------- Plan ----------

def plan_for(db: Session, user_id: str, period: Period, settings: Settings) -> dict:
    """只看已提交的最新版本，不读新交易。"""
    current = latest_version(db, user_id)
    gaps: list[str] = []
    coverage = "unavailable"
    if current is not None:
        conns = current.dashboard.get("connections", [])
        start, end = period.start.isoformat(), period.end.isoformat()
        covered = [c for c in conns if c.get("coverage") and c["coverage"]["from"] <= start and end <= c["coverage"]["through"]]
        overlapping = [c for c in conns if c.get("coverage") and c["coverage"]["from"] <= end and start <= c["coverage"]["through"]]
        coverage = "complete" if conns and len(covered) == len(conns) else ("partial" if overlapping else "unavailable")
        for c in conns:
            if c not in covered:
                through = c["coverage"]["through"] if c.get("coverage") else None
                gaps.append(f"{c['institution']}：目前数据截至 {through}，放行后先同步再判断。" if through
                            else f"{c['institution']}：交易覆盖未知。")
    else:
        gaps.append("还没有任何账本版本。")
    if has_plaid(db, user_id):
        source = "放行后先同步已连接的银行"
    else:
        source = "使用当前固定数据"
    writer = f"模型 {settings.llm_model} 只负责措辞" if settings.llm_model and settings.llm_api_key and settings.llm_base_url else "规则模板撰写"
    method = (f"{source}，按报告最后一天截止重算并逐项核账（规则 {Rules().version}）；金额全部取自账本，{writer}；"
              "列出可疑支付提示；验收后冻结为不可变报告。")
    return {"expectedCoverage": coverage, "gaps": gaps, "method": method}


def _report_exists(db: Session, user_id: str, period: Period) -> bool:
    return db.scalars(select(FrozenReport.id).where(
        FrozenReport.user_id == user_id, FrozenReport.kind == period.kind,
        FrozenReport.period_from == period.start, FrozenReport.period_through == period.end)).first() is not None


def ensure_plans(db: Session, user_id: str, today: date, settings: Settings) -> list[ReportJob]:
    """为最近到期的周报、月报各建一项 Plan（已有作业或已冻结报告的期不再重复）。"""
    created = []
    for period in due_periods(today):
        exists = db.scalars(select(ReportJob).where(
            ReportJob.user_id == user_id, ReportJob.kind == period.kind,
            ReportJob.period_from == period.start, ReportJob.period_through == period.end)).first()
        if exists is not None or _report_exists(db, user_id, period):
            continue
        for old in db.scalars(select(ReportJob).where(
                ReportJob.user_id == user_id, ReportJob.kind == period.kind, ReportJob.status == "plan_pending")):
            old.status, old.message = "superseded", "已有更新的一份 Plan，这一份没有放行，已作废。"
        job = ReportJob(id=f"rj_{uuid.uuid4().hex[:20]}", user_id=user_id, kind=period.kind, period_from=period.start,
                        period_through=period.end, status="plan_pending", plan=plan_for(db, user_id, period, settings))
        db.add(job)
        db.flush()
        _audit(db, user_id, "report.plan", job=job.id, kind=period.kind, period=period.api())
        created.append(job)
    db.flush()
    return created


def scheduled_users(db: Session, settings: Settings) -> list[str]:
    rows = db.scalars(select(LedgerVersion.user_id).where(LedgerVersion.is_latest)).all()
    return sorted(set(rows))


def demo_today(db: Session, user_id: str) -> date | None:
    """演示实例：以合成数据截止日的次日为“今天”，让周期落在合成数据里。"""
    current = latest_version(db, user_id)
    return current.cutoff + timedelta(days=1) if current is not None else None


# ---------- 读取 ----------

def list_jobs(db: Session, user_id: str, now: datetime) -> list[dict]:
    jobs = db.scalars(select(ReportJob).where(ReportJob.user_id == user_id)
                      .order_by(ReportJob.period_through.desc(), ReportJob.kind, ReportJob.created_at.desc())).all()
    for job in jobs:
        _expire_stale(db, job, now)
    return [job_api(j) for j in jobs]


def get_owned(db: Session, user_id: str, job_id: str, now: datetime) -> ReportJob:
    job = db.get(ReportJob, job_id)
    if job is None or job.user_id != user_id:
        raise ApiError(404, "NOT_FOUND", "没有该报告作业。")
    _expire_stale(db, job, now)
    return job


# ---------- 放行 ----------

def authorize(db: Session, user_id: str, job_id: str, now: datetime) -> dict:
    job = get_owned(db, user_id, job_id, now)
    if job.status not in AUTHORIZABLE:
        raise ApiError(409, "INVALID_STATE", "该作业正在生成或已被取代，不能放行。")
    job.status, job.message = "generating", "已放行，正在同步并生成草稿。"
    job.authorized_by, job.authorized_at = user_id, now
    _audit(db, user_id, "report.authorize", job=job.id, period=period_of(job).api())
    db.flush()
    db.info.setdefault("after_commit", []).append(("report_generate", job.id, False))
    return job_api(job)


QUICK_RANGES = ("last7", "month_to_date")


def quick_period(range_: str, today: date) -> Period:
    """一键生成：截止到昨天（PT），近 7 天或本月至今（1 号当天则为上个整月）。"""
    end = today - timedelta(days=1)
    if range_ == "last7":
        return Period("weekly", end - timedelta(days=6), end)
    return Period("monthly", end.replace(day=1), end)


def create_quick(db: Session, user_id: str, range_: str, settings: Settings, now: datetime) -> dict:
    """本人点击“立即生成简报”：建作业（或复用同一日期范围的已有作业）并直接放行。点击本身就是放行，写审计。"""
    if range_ not in QUICK_RANGES:
        raise ApiError(400, "BAD_REQUEST", "range 只能是 last7 或 month_to_date。")
    period = quick_period(range_, pt_today(now))
    job = db.scalars(select(ReportJob).where(
        ReportJob.user_id == user_id, ReportJob.kind == period.kind,
        ReportJob.period_from == period.start, ReportJob.period_through == period.end)).first()
    if job is not None and job.status == "generating":
        _expire_stale(db, job, now)
        if job.status == "generating":
            return job_api(job)
    if job is None:
        job = ReportJob(id=f"rj_{uuid.uuid4().hex[:20]}", user_id=user_id, kind=period.kind, period_from=period.start,
                        period_through=period.end, status="plan_pending", plan=plan_for(db, user_id, period, settings))
        db.add(job)
        db.flush()
    _audit(db, user_id, "report.quick", job=job.id, range=range_, period=period.api())
    if job.status == "superseded":
        job.status = "plan_pending"
    return authorize(db, user_id, job.id, now)


def _previous_totals(view: LedgerView, period: Period) -> dict | None:
    prev = previous_period(period)
    totals = view.totals(prev.start, prev.end)
    return totals if totals["coverage"] == "complete" else None


def _chain(provider) -> list[Provider]:
    if provider is None:
        return []
    return list(provider) if isinstance(provider, (list, tuple)) else [provider]


def report_chain(db: Session, user_id: str, settings: Settings, provider) -> list:
    """这个用户写简报可以用哪些模型：没同意用 AI 就一个都不用（只用规则稿）；朋友不用 DeepSeek。"""
    from ..accounts import ai_allowed, is_legacy
    if not ai_allowed(db, user_id, settings):
        return []
    chain = _chain(provider)
    if not is_legacy(settings, user_id):
        chain = [c for c in chain if isinstance(c, OpenAIResponsesProvider)]
    return chain


def build_draft(db: Session, job: ReportJob, settings: Settings, now: datetime, provider,
                gaps: list[str] | None = None, deadline: float | None = None) -> None:
    """按期末重算看板并核账；成功 → draft，失败 → check_failed（试跑未通过）。"""
    period = period_of(job)
    rules = rules_for_user(db, job.user_id, settings)
    try:
        snapshot = load_snapshot(db, job.user_id, settings, period, now)
        dashboard, view = build_dashboard(snapshot, rules)
        subscriptions = build_subscriptions(view)
        checks = verify(dashboard, view)
        totals = dashboard["week" if period.kind == "weekly" else "month"]
        if totals["period"] != period.api():
            raise ReconciliationError("报告日期范围与重算看板的日期范围不一致")
        alerts = build_alerts(view, period, AlertRules())
        facts = build_facts(view, dashboard, subscriptions, period, alerts, _previous_totals(view, period),
                            send_merchants=settings.llm_send_merchants, address=settings.for_user(job.user_id).report_address,
                            generated_on=pt_today(now))
    except SourceGap as error:
        job.status, job.draft, job.body, job.message = "check_failed", None, None, f"试跑未通过：{error}"
        _audit(db, job.user_id, "report.check_failed", job=job.id, reason=str(error))
        return
    except ReconciliationError as error:
        job.status, job.draft, job.body, job.message = "check_failed", None, None, f"试跑未通过：{error}"
        _audit(db, job.user_id, "report.check_failed", job=job.id, reason=str(error))
        return

    # 依次尝试：首选模型 → 备选模型 → 规则稿。每份模型稿都要通过严格校验才采用。
    brief, generator, failures = None, {"kind": "rules", "model": None}, []
    for candidate in report_chain(db, job.user_id, settings, provider):
        if isinstance(candidate, OpenAIResponsesProvider):
            if ai_budget.remaining(db, job.user_id, settings, "report", now) <= 0:
                failures.append(f"{candidate.name}：今天的 OpenAI 简报额度已用完")
                continue
            ai_budget.record(db, job.user_id, "report", 1, now)
        started = time.monotonic()
        try:
            brief = render(candidate.write(facts, deadline), facts, strict=True)
            generator = {"kind": "model", "model": candidate.name}
            logger.info("报告 %s 由 %s 撰写，用时 %.1f 秒", job.id, candidate.name, time.monotonic() - started)
            break
        except (LlmUnavailable, BriefInvalid) as error:
            failures.append(f"{candidate.name}：{error}")
            logger.warning("报告 %s 的 %s 稿未采用（%.1f 秒）：%s", job.id, candidate.name,
                           time.monotonic() - started, error)
    note = None
    if failures:
        tail = f"由 {generator['model']} 撰写。" if brief is not None else "已改用规则稿。"
        note = f"模型稿未采用（{'；'.join(failures)}），{tail}"
    if brief is None:
        brief = render(rules_draft(facts), facts, strict=False)
    brief["generator"] = generator

    job.draft = {"version": dashboard["version"], "brief": brief, "alerts": alerts, "checks": checks}
    highlights = [s["body"] for s in brief["sections"] if s["slot"] in ("spending", "categories")]
    job.body = {"dashboard": dashboard, "subscriptions": subscriptions, "highlights": highlights}
    job.status = "draft"
    partial = f"截至 {period.end.month} 月 {period.end.day} 日，这个月还没结束" if (
        period.kind == "monthly" and not is_full_month(period.start, period.end)) else None
    job.message = "；".join(x for x in [partial, *(gaps or []), note] if x) or "草稿已生成，请检查后验收。"
    _audit(db, job.user_id, "report.draft", job=job.id, version=dashboard["version"], generator=generator["kind"],
           alerts=len(alerts), checks=len(checks))


def generate(SessionMaker, settings: Settings, job_id: str, *, provider=None, plaid_client=None,
             now=lambda: datetime.now(timezone.utc)) -> str:
    """放行后的后台步骤（无服务器部署在请求内执行）：先同步银行，再生成草稿。返回最终状态。

    provider 可以是单个模型或按顺序尝试的模型列表；所有模型调用共用 llm_budget_seconds 的总时间。
    """
    deadline = time.monotonic() + settings.llm_budget_seconds
    try:
        gaps: list[str] = []
        with SessionMaker() as db:
            job = db.get(ReportJob, job_id)
            user_id = job.user_id
            conns = db.scalars(select(SourceConnection).where(
                SourceConnection.user_id == user_id, SourceConnection.source_kind == "plaid")).all()
            conn_ids = [(c.id, c.institution) for c in conns]
        if conn_ids:
            from .. import services
            from ..plaid_service import run_job as run_plaid
            for conn_id, institution in conn_ids:
                with SessionMaker() as db:
                    sync = services.enqueue_sync(db, db.get(SourceConnection, conn_id), refresh=False)
                    db.info.pop("after_commit", None)
                    db.commit()
                    sync_id = sync.id
                if run_plaid(SessionMaker, settings, sync_id, client=plaid_client) == "failed":
                    gaps.append(f"{institution} 同步失败，使用上次成功同步的数据")
        with SessionMaker() as db:
            job = db.get(ReportJob, job_id)
            if job.status != "generating":
                return job.status
            build_draft(db, job, settings, now(), provider, gaps, deadline)
            db.commit()
            return job.status
    except Exception:  # 后台作业绝不能停在 generating
        logger.exception("报告作业 %s 意外失败", job_id)
        with SessionMaker() as db:
            job = db.get(ReportJob, job_id)
            job.status, job.message = "check_failed", "生成时发生内部错误，可以重新放行。"
            _audit(db, job.user_id, "report.check_failed", job=job_id, reason="internal")
            db.commit()
        return "check_failed"


# ---------- 定时自动生成并发邮件 ----------

def next_auto_job(db: Session, user_id: str) -> ReportJob | None:
    """最早的一项待放行 Plan。每次定时任务只处理一项，保证在函数时限内完成。"""
    return db.scalars(select(ReportJob).where(ReportJob.user_id == user_id, ReportJob.status == "plan_pending")
                      .order_by(ReportJob.period_through, ReportJob.created_at)).first()


def auto_authorize(db: Session, job: ReportJob, now: datetime) -> None:
    """REPORT_AUTO_GENERATE：由定时任务代为放行（本人事先在配置里同意），审计里注明 auto。"""
    job.status, job.message = "generating", "定时任务已自动放行，正在同步并生成草稿。"
    job.authorized_by, job.authorized_at = job.user_id, now
    _audit(db, job.user_id, "report.authorize", job=job.id, period=period_of(job).api(), auto=True)
    db.flush()


def email_text(job: ReportJob, site: str | None) -> tuple[str, str]:
    """把草稿简报排成纯文本邮件：标题、开场白、各段、需要留意的提示、网站链接。"""
    brief = (job.draft or {}).get("brief") or {}
    alerts = (job.draft or {}).get("alerts") or []
    title = brief.get("title") or "账目简报"
    lines = [title, "", brief.get("lede", "")]
    for section in brief.get("sections", []):
        lines += ["", f"【{section.get('heading', '')}】", section.get("body", "")]
    if alerts:
        lines += ["", "【需要留意】"] + [f"· {a.get('text', '')}" for a in alerts[:5]]
    model = (brief.get("generator") or {}).get("model")
    lines += ["", "—— 您的管家" + (f"（{model} 执笔）" if model else "")]
    if site:
        lines += ["", f"完整报告与验收：{site}/#reports"]
    return title, "\n".join(lines).strip() + "\n"


# ---------- 验收 ----------

def report_id_for(user_id: str, period: Period, revision: int) -> str:
    owner = hashlib.sha256(user_id.encode()).hexdigest()[:6]
    return f"{period.kind[0]}-{period.end.strftime('%Y%m%d')}-r{revision}-{owner}"


def approve(db: Session, user_id: str, job_id: str, now: datetime) -> dict:
    job = get_owned(db, user_id, job_id, now)
    if job.status != "draft" or not job.draft or not job.body:
        raise ApiError(409, "INVALID_STATE", "只有草稿可以验收。")
    period = period_of(job)
    revision = (db.scalar(select(func.max(FrozenReport.revision)).where(
        FrozenReport.user_id == user_id, FrozenReport.kind == period.kind,
        FrozenReport.period_from == period.start, FrozenReport.period_through == period.end)) or 0) + 1
    report_id = report_id_for(user_id, period, revision)
    draft, body = job.draft, job.body
    header = {"id": report_id, "kind": period.kind, "period": period.api(), "revision": revision,
              "version": draft["version"], "approvedAt": _iso(now), "title": draft["brief"]["title"],
              "alertCount": len(draft["alerts"])}
    db.add(FrozenReport(
        id=report_id, user_id=user_id, kind=period.kind, revision=revision, version=draft["version"],
        period_from=period.start, period_through=period.end, approved_at=now,
        body={"header": header, "dashboard": body["dashboard"], "subscriptions": body["subscriptions"],
              "highlights": body["highlights"], "extraSections": [], "brief": draft["brief"], "alerts": draft["alerts"]},
    ))
    job.status, job.report_id, job.approved_by, job.approved_at = "frozen", report_id, user_id, now
    job.message = f"已验收并冻结为报告 {report_id}（修订 {revision}）。"
    _audit(db, user_id, "report.approve", job=job.id, report=report_id, revision=revision, version=draft["version"])
    db.flush()
    return job_api(job)
