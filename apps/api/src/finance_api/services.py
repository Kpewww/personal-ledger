"""同步作业、幂等与问答服务（不含 HTTP 细节）。"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .api.errors import ApiError
from .db.models import AuditLog, GeneratedAnswer, IdempotencyRecord, SavedAnalysis, SourceConnection, SyncJob
from .money import fmt_usd
from .store import canonical_digest, get_version, latest_version


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


# ---------- 幂等 ----------

def idempotent(db: Session, user_id: str, route: str, key: str | None, payload: dict, handler):
    """同一身份 + 路由 + 键：相同输入重放首次结果，不同输入 409。只缓存成功结果。"""
    if not key or len(key) > 128:
        raise ApiError(400, "BAD_REQUEST", "需要 1–128 字符的 Idempotency-Key。")
    digest = canonical_digest(payload)
    found = db.scalars(select(IdempotencyRecord).where(
        IdempotencyRecord.user_id == user_id, IdempotencyRecord.route == route, IdempotencyRecord.key == key)).first()
    if found is not None:
        if found.request_digest != digest:
            raise ApiError(409, "IDEMPOTENCY_CONFLICT", "同一幂等键对应了不同的请求。")
        return found.status_code, found.body
    status, body = handler()
    db.add(IdempotencyRecord(user_id=user_id, route=route, key=key, request_digest=digest, status_code=status, body=body))
    try:
        db.flush()
    except IntegrityError:  # 并发的同键请求：以先写入者为准，本次的副作用随回滚撤销
        db.rollback()
        found = db.scalars(select(IdempotencyRecord).where(
            IdempotencyRecord.user_id == user_id, IdempotencyRecord.route == route, IdempotencyRecord.key == key)).first()
        if found is not None and found.request_digest == digest:
            return found.status_code, found.body
        raise ApiError(409, "IDEMPOTENCY_CONFLICT", "同一幂等键对应了不同的请求。")
    return status, body


# ---------- 同步作业 ----------

def job_api(job: SyncJob) -> dict:
    return {"id": job.id, "connectionId": job.connection_id, "status": job.status,
            "previousVersion": job.previous_version, "resultVersion": job.result_version, "message": job.message}


STALE_JOB_AFTER = timedelta(minutes=10)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def active_job(db: Session, user_id: str, connection_id: str) -> SyncJob | None:
    """返回仍在进行的作业；超过 10 分钟没有进展的判为超时失败，不再合并。"""
    job = db.scalars(select(SyncJob).where(
        SyncJob.user_id == user_id, SyncJob.connection_id == connection_id,
        SyncJob.status.in_(("queued", "running"))).order_by(SyncJob.created_at.desc())).first()
    if job is None:
        return None
    if datetime.now(timezone.utc) - _aware(job.updated_at) > STALE_JOB_AFTER:
        job.status, job.message = "failed", "作业超时未完成，已保留上次成功快照。"
        db.add(AuditLog(user_id=user_id, action="sync.job_stale", detail={"job": job.id}))
        db.flush()
        return None
    return job


def fail_interrupted_jobs(db: Session) -> int:
    """服务启动时调用：上次进程留下的排队/运行中作业已无人执行，标为失败。"""
    jobs = db.scalars(select(SyncJob).where(SyncJob.status.in_(("queued", "running")))).all()
    for job in jobs:
        job.status, job.message = "failed", "服务重启，作业中断，已保留上次成功快照。"
    db.flush()
    return len(jobs)


PULL_JOBS_PER_HOUR = 12


def request_sync(db: Session, user_id: str, connection_id: str, jobs_per_hour: int, *, mode: str = "refresh",
                 refresh_daily_limit: int = 5, now: datetime | None = None) -> dict:
    """refresh：请银行立即更新（按次计费，需连接支持，有每日上限）；pull：只取 Plaid 已有的最新数据（免费）。"""
    if mode not in ("refresh", "pull"):
        raise ApiError(400, "BAD_REQUEST", "mode 只能是 refresh 或 pull。")
    conn = db.get(SourceConnection, connection_id)
    if conn is None or conn.user_id != user_id:
        raise ApiError(404, "NOT_FOUND", "没有该连接。")
    if mode == "refresh" and not conn.can_request_update:
        raise ApiError(409, "UNSUPPORTED", "该连接不支持按需请求更新。")
    active = active_job(db, user_id, connection_id)
    if active is not None:
        return job_api(active)  # 连续点击、打开页面时的自动拉取都合并为同一个作业
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(hours=1)
    recent = db.scalar(select(func.count()).select_from(SyncJob).where(
        SyncJob.user_id == user_id, SyncJob.connection_id == connection_id, SyncJob.mode == mode,
        SyncJob.created_at >= since))
    if recent >= (jobs_per_hour if mode == "refresh" else PULL_JOBS_PER_HOUR):
        raise ApiError(429, "RATE_LIMITED", "请求更新过于频繁，请稍后再试。")
    if mode == "refresh":
        from .timeutil import PT
        day_start = datetime.combine(now.astimezone(PT).date(), datetime.min.time(), tzinfo=PT).astimezone(timezone.utc)
        today = db.scalar(select(func.count()).select_from(SyncJob).where(
            SyncJob.user_id == user_id, SyncJob.connection_id == connection_id, SyncJob.mode == "refresh",
            SyncJob.created_at >= day_start))
        if today >= refresh_daily_limit:
            raise ApiError(429, "RATE_LIMITED", f"今天已向银行请求更新 {today} 次，达到每日上限（按次计费）；数据仍会自动同步。")
    current = latest_version(db, user_id)
    job = SyncJob(id=new_id("job"), user_id=user_id, connection_id=connection_id, status="queued", mode=mode,
                  previous_version=current.id if current else None)
    db.add(job)
    db.flush()
    run_job(db, job, conn, refresh=mode == "refresh")
    return job_api(job)


def enqueue_sync(db: Session, conn: SourceConnection, *, refresh: bool) -> SyncJob:
    """webhook 等内部触发：已有排队/运行中的作业时合并，不重复创建。"""
    active = active_job(db, conn.user_id, conn.id)
    if active is not None:
        return active
    current = latest_version(db, conn.user_id)
    job = SyncJob(id=new_id("job"), user_id=conn.user_id, connection_id=conn.id, status="queued",
                  mode="refresh" if refresh else "pull", previous_version=current.id if current else None)
    db.add(job)
    db.flush()
    run_job(db, job, conn, refresh=refresh)
    return job


def run_job(db: Session, job: SyncJob, conn: SourceConnection, *, refresh: bool) -> None:
    """本地来源（合成、固定快照）在受理时即完成。
    Plaid 作业保持 queued，事务提交后交给后台执行器（db.info["after_commit"]）。"""
    if conn.source_kind in ("demo", "snapshot"):
        job.status = "no_changes"
        job.result_version = job.previous_version
        job.message = "固定快照数据没有变化，看板版本不变。"
    elif conn.source_kind == "plaid":
        db.info.setdefault("after_commit", []).append(("plaid_sync", job.id, refresh))
    else:
        job.status = "failed"
        job.result_version = None
        job.message = "该来源没有可用的同步实现，已保留上次成功快照。"
    db.add(AuditLog(user_id=job.user_id, action="sync.job", detail={"job": job.id, "status": job.status}))
    db.flush()


def get_job(db: Session, user_id: str, job_id: str) -> dict:
    job = db.get(SyncJob, job_id)
    if job is None or job.user_id != user_id:
        raise ApiError(404, "NOT_FOUND", "没有该作业。")
    return job_api(job)


# ---------- 问答 ----------

def _resolve(dashboard: dict, field: str):
    value = dashboard
    for part in field.split("."):
        if not isinstance(value, dict) or part not in value:
            raise KeyError(field)
        value = value[part]
    return value


def ask(db: Session, user_id: str, payload: dict, report_ids: set[str]) -> dict:
    question = payload.get("question")
    version_id = payload.get("version")
    if not isinstance(question, str) or not 1 <= len(question) <= 2000 or not isinstance(version_id, str) or not version_id:
        raise ApiError(400, "BAD_REQUEST", "需要问题（1–2000 字）和数据版本。")
    version = get_version(db, user_id, version_id)
    if version is None:
        raise ApiError(409, "VERSION_EXPIRED", "该数据版本已失效，请重新读取看板。")
    report_id = payload.get("reportId")
    if report_id is not None and report_id not in report_ids:
        raise ApiError(404, "NOT_FOUND", "没有该报告。")
    dashboard = version.dashboard
    if not dashboard.get("canAskGpt"):
        raise ApiError(503, "AI_UNAVAILABLE", "问答能力尚未启用。")
    body = demo_answer(dashboard, question)
    if body is None:
        raise ApiError(503, "AI_UNAVAILABLE", "模型尚未接入；当前只回答分类图与净消费差异的样例问题。")
    body["id"] = new_id("ans")
    db.add(GeneratedAnswer(id=body["id"], user_id=user_id, body=body))
    db.flush()
    return body


def demo_answer(dashboard: dict, question: str) -> dict | None:
    """无模型时的确定性回答：解释饼图分母与本月净消费的差额，数字全部取自账本字段。"""
    if "分类" not in question or not any(k in question for k in ("净消费", "总花费", "花费")):
        return None
    sp, month = dashboard["spending"], dashboard["month"]
    if sp["pieDenominatorCents"] is None or month["personalNetCents"] is None:
        return None
    negative = [c for c in sp["categories"] if c["netCents"] < 0]
    neg_text = "、".join(f"{c['label']}净退款为 {fmt_usd(-c['netCents'])}" for c in negative) or "没有负分类"
    prefix = "这是合成样例。" if dashboard["sourceMode"] == "demo" else ""
    answer = (f"{prefix}正分类合计 {fmt_usd(sp['pieDenominatorCents'])}，{neg_text}，"
              f"另收到 Zelle 分摊 {fmt_usd(month['zelleSplitCents'])}，本月个人净消费为 {fmt_usd(month['personalNetCents'])}。")
    period = month["period"]
    fields = [("饼图分母", "spending.pieDenominatorCents"),
              ("、".join(c["label"] for c in negative) + "净退款" if negative else "负分类合计", "spending.negativeCategoryNetCents"),
              ("Zelle 分摊", "month.zelleSplitCents"),
              ("本月个人净消费", "month.personalNetCents")]
    return {"origin": "app", "version": dashboard["version"], "period": period, "question": question, "answer": answer,
            "evidence": [{"label": label, "valueCents": _resolve(dashboard, f), "field": f, "period": period} for label, f in fields]}


def save_analysis(db: Session, user_id: str, payload: dict) -> dict:
    if "answerId" in payload:
        answer = db.get(GeneratedAnswer, payload["answerId"]) if isinstance(payload["answerId"], str) else None
        if answer is None or answer.user_id != user_id:
            raise ApiError(404, "NOT_FOUND", "没有可保存的回答。")
        existing = db.get(SavedAnalysis, answer.id)
        if existing is not None:
            return existing.body
        record = SavedAnalysis(id=answer.id, user_id=user_id, origin="app", body=answer.body)
    else:
        record = _chatgpt_record(db, user_id, payload)
    db.add(record)
    db.add(AuditLog(user_id=user_id, action="analysis.save", detail={"id": record.id, "origin": record.origin}))
    db.flush()
    return record.body


def _chatgpt_record(db: Session, user_id: str, payload: dict) -> SavedAnalysis:
    required = ("origin", "version", "period", "question", "answer", "evidence")
    if payload.get("origin") != "chatgpt" or not all(k in payload for k in required):
        raise ApiError(400, "BAD_REQUEST", "需要选定的问答、版本、期间及证据。")
    question, answer = payload["question"], payload["answer"]
    if not (isinstance(question, str) and 1 <= len(question) <= 2000 and isinstance(answer, str) and 1 <= len(answer) <= 20000):
        raise ApiError(400, "BAD_REQUEST", "问题或回答长度不符合要求。")
    period, evidence = payload["period"], payload["evidence"]
    if not isinstance(period, dict) or not isinstance(evidence, list):
        raise ApiError(400, "BAD_REQUEST", "期间或证据格式不正确。")
    version = get_version(db, user_id, payload["version"]) if isinstance(payload["version"], str) else None
    if version is None:
        raise ApiError(409, "VERSION_EXPIRED", "该数据版本已失效。")
    periods = [version.dashboard["week"]["period"], version.dashboard["month"]["period"]]
    if period not in periods:
        raise ApiError(400, "BAD_REQUEST", "期间与该版本的周或月期间不符。")
    for e in evidence:
        try:
            ok = isinstance(e, dict) and e.get("period") in periods and _resolve(version.dashboard, e["field"]) == e["valueCents"]
        except (KeyError, TypeError):
            ok = False
        if not ok:
            raise ApiError(400, "BAD_REQUEST", "证据与该版本账本不一致，未保存。")
    body = {k: payload[k] for k in required}
    body["id"] = new_id("saved")
    return SavedAnalysis(id=body["id"], user_id=user_id, origin="chatgpt", body=body)


def list_saved(db: Session, user_id: str) -> list[dict]:
    rows = db.scalars(select(SavedAnalysis).where(SavedAnalysis.user_id == user_id)
                      .order_by(SavedAnalysis.created_at.desc())).all()
    return [r.body for r in rows]


def get_saved(db: Session, user_id: str, analysis_id: str) -> dict:
    row = db.get(SavedAnalysis, analysis_id)
    if row is None or row.user_id != user_id:
        raise ApiError(404, "NOT_FOUND", "没有该条已存分析。")
    return row.body


def delete_saved(db: Session, user_id: str, analysis_id: str) -> None:
    row = db.get(SavedAnalysis, analysis_id)
    if row is None or row.user_id != user_id:
        raise ApiError(404, "NOT_FOUND", "没有该条已存分析。")
    db.delete(row)
    db.add(AuditLog(user_id=user_id, action="analysis.delete", detail={"id": analysis_id}))
    db.flush()
