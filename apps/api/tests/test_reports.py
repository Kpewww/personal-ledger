"""报告作业：到期周期、可疑支付提示、模板简报、模型措辞的校验与回退、状态机、定时任务与审计。
模型一律用脚本化假接口（httpx.MockTransport），不调用真实服务。"""
import json
import re
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from finance_api.api.app import create_app
from finance_api.config import DEMO_USER_ID, Settings
from finance_api.db.models import AuditLog, FrozenReport, ReportJob
from finance_api.db.session import migrate
from finance_api.ledger.engine import build_dashboard
from finance_api.ledger.model import snapshot_from_dict
from finance_api.ledger.rules import Rules
from finance_api.ledger.subscriptions import build_subscriptions
from finance_api.reports import jobs as report_jobs
from finance_api.reports.alerts import build_alerts
from finance_api.reports.brief import BriefInvalid, build_facts, render, rules_draft
from finance_api.reports.llm import LlmUnavailable, OpenAICompatProvider
from finance_api.reports.periods import Period, latest_monthly, latest_weekly
from finance_api.store import ensure_user, publish_snapshot

from conftest import demo_raw, make_raw

import check_contract


# ---------- 周期 ----------

def test_due_periods_saturday_and_first_of_month():
    assert latest_weekly(date(2026, 3, 7)) == Period("weekly", date(2026, 2, 28), date(2026, 3, 6))   # 周六当天
    assert latest_weekly(date(2026, 3, 13)) == Period("weekly", date(2026, 2, 28), date(2026, 3, 6))  # 周五仍是上一期
    assert latest_weekly(date(2026, 3, 8)) == latest_weekly(date(2026, 3, 7))                          # 错过周六，周日补上
    assert latest_weekly(date(2027, 1, 2)) == Period("weekly", date(2026, 12, 26), date(2027, 1, 1))   # 跨年
    assert latest_monthly(date(2026, 1, 1)) == Period("monthly", date(2025, 12, 1), date(2025, 12, 31))
    assert latest_monthly(date(2028, 3, 15)) == Period("monthly", date(2028, 2, 1), date(2028, 2, 29))  # 闰年 2 月


# ---------- 可疑支付提示 ----------

WEEK = Period("weekly", date(2026, 2, 28), date(2026, 3, 6))


def view_of(raw):
    _, view = build_dashboard(snapshot_from_dict(raw), Rules())
    return view


def spend(day, cents, merchant, cat="shopping", tid=None):
    t = {"postedOn": day, "amountCents": cents, "category": cat, "channel": "card", "merchant": merchant}
    if tid:
        t["id"] = tid
    return t


def kinds(alerts, spikes=False):
    """单条扣款规则的用例不关心类别异常（它由自己的用例覆盖）。"""
    return [a["kind"] for a in alerts if spikes or a["kind"] != "category_spike"]


def test_large_charge_threshold_is_300_dollars():
    v = view_of(make_raw([spend("2026-03-02", 29_999, "合成店 A"), spend("2026-03-03", 30_000, "合成店 B")]))
    alerts = build_alerts(v, WEEK)
    assert kinds(alerts) == ["large_charge"] and alerts[0]["amountCents"] == 30_000
    assert alerts[0]["severity"] == "warn" and alerts[0]["merchant"] == "合成店 B" and alerts[0]["postedOn"] == "2026-03-03"
    assert "$300.00" in alerts[0]["text"]


def test_large_relative_to_merchant_history():
    hist = [spend(f"2026-02-{d:02d}", 2_500, "合成咖啡") for d in (2, 9, 16)]
    v = view_of(make_raw(hist + [spend("2026-03-02", 8_000, "合成咖啡")]))
    alerts = build_alerts(v, WEEK)
    assert kinds(alerts) == ["large_charge"] and "3.2 倍" in alerts[0]["text"]
    v = view_of(make_raw(hist + [spend("2026-03-02", 7_000, "合成咖啡")]))   # 2.8 倍不提示
    assert kinds(build_alerts(v, WEEK)) == []


def test_duplicate_within_three_days_only():
    v = view_of(make_raw([spend("2026-03-01", 4_200, "合成影院"), spend("2026-03-04", 4_200, "合成影院")]))
    assert kinds(build_alerts(v, WEEK)) == ["duplicate_charge"]
    v = view_of(make_raw([spend("2026-03-01", 4_200, "合成影院"), spend("2026-03-05", 4_200, "合成影院")]))
    assert build_alerts(v, WEEK) == []
    v = view_of(make_raw([spend("2026-03-01", 600, "合成咖啡"), spend("2026-03-02", 600, "合成咖啡")]))  # $6 日常不提示
    assert build_alerts(v, WEEK) == []


def test_new_merchant_needs_complete_lookback():
    txs = [spend("2026-01-05", 1_000, "老店"), spend("2026-03-03", 15_000, "新店")]
    assert kinds(build_alerts(view_of(make_raw(txs, coverage=("2025-12-01", None))), WEEK), spikes=True) == ["new_merchant_large"]
    # 覆盖从 2 月 20 日才开始：无法断定“首次”，不提示
    assert build_alerts(view_of(make_raw(txs[1:], coverage=("2026-02-20", None))), WEEK) == []


def test_recurring_price_change():
    txs = [spend("2026-01-03", 1_500, "合成流媒体", "subscriptions"), spend("2026-02-02", 1_500, "合成流媒体", "subscriptions"),
           spend("2026-03-03", 1_800, "合成流媒体", "subscriptions")]
    alerts = build_alerts(view_of(make_raw(txs)), WEEK)
    assert kinds(alerts) == ["subscription_price_change"] and "上涨" in alerts[0]["text"]


def test_unmatched_refund_is_alerted():
    raw = make_raw([spend("2026-03-02", 1_000, "合成店"),
                    {"id": "r", "postedOn": "2026-03-03", "amountCents": -400, "refundOf": "missing", "channel": "card"}])
    alerts = build_alerts(view_of(raw), WEEK)
    assert kinds(alerts) == ["refund_unmatched"] and alerts[0]["amountCents"] == -400


def test_category_spike_against_complete_history():
    hist = [spend((date(2026, 2, 27) - timedelta(days=7 * k)).isoformat(), 2_000, f"合成餐厅{k}", "dining") for k in range(8)]
    raw = make_raw(hist + [spend("2026-03-02", 9_000, "合成餐厅新", "dining")], coverage=("2025-12-01", None))
    alerts = build_alerts(view_of(raw), WEEK)
    assert "category_spike" in kinds(alerts, spikes=True)
    spike = next(a for a in alerts if a["kind"] == "category_spike")
    assert spike["amountCents"] == 9_000 and "餐饮" in spike["text"]
    # 历史覆盖不足两期：不比较
    assert "category_spike" not in kinds(spikes=True, alerts=build_alerts(view_of(make_raw(hist[:1] + [spend("2026-03-02", 9_000, "x", "dining")],
                                                                         coverage=("2026-02-20", None))), WEEK))


def test_alerts_match_schema_and_warn_first():
    raw = make_raw([spend("2026-03-01", 4_200, "合成影院"), spend("2026-03-02", 4_200, "合成影院"),
                    spend("2026-03-03", 50_000, "合成家电"),
                    {"id": "r", "postedOn": "2026-03-03", "amountCents": -400, "refundOf": "missing", "channel": "card"}])
    alerts = build_alerts(view_of(raw), WEEK)
    assert [a["severity"] for a in alerts] == ["warn", "warn", "info"]
    for a in alerts:
        check_contract.validate({"$ref": "#/components/schemas/Alert"}, a)


# ---------- 简报 ----------

def facts_for(raw, period=WEEK, send_merchants=True):
    snap = snapshot_from_dict(raw)
    d, view = build_dashboard(snap, Rules())
    subs = build_subscriptions(view)
    alerts = build_alerts(view, period)
    return build_facts(view, d, subs, period, alerts, None, send_merchants=send_merchants), d, alerts


def test_rules_brief_numbers_come_from_dashboard():
    facts, d, _ = facts_for(make_raw([spend("2026-03-02", 1_234, "合成店"), spend("2026-03-03", 30_000, "合成家电")]))
    brief = render(rules_draft(facts), facts, strict=False)
    assert brief["title"] == "2 月 28 日（周六）到 3 月 6 日（周五）账目"
    assert "$312.34" in brief["lede"] and d["week"]["personalNetCents"] == 31_234
    assert [s["slot"] for s in brief["sections"]] == ["spending", "categories", "watch", "closing"]
    check_contract.validate({"$ref": "#/components/schemas/ReportBrief"}, {**brief, "generator": {"kind": "rules", "model": None}})


def test_merchants_withheld_when_disabled():
    facts, _, _ = facts_for(make_raw([spend("2026-03-02", 1_234, "合成店")]), send_merchants=False)
    assert not any(k.startswith("merchant_") for k in facts["values"])
    assert "合成店" not in json.dumps(facts, ensure_ascii=False)


MODEL_DRAFT = {"title": "{{period}}，小结", "lede": "这周一共花了 {{net}}。",
               "sections": [{"slot": "closing", "heading": "最后", "body": "下周见。"},
                            {"slot": "spending", "heading": "花了多少", "body": "本人净消费 {{net}}，主要在{{cat_1}}。"}]}


def test_render_strict_fills_and_orders():
    facts, _, _ = facts_for(make_raw([spend("2026-03-02", 1_234, "合成店")]))
    brief = render(MODEL_DRAFT, facts, strict=True)
    assert brief["lede"] == "这周一共花了 $12.34。" and [s["slot"] for s in brief["sections"]] == ["spending", "closing"]


@pytest.mark.parametrize("bad", [
    {**MODEL_DRAFT, "lede": "这周花了 $12.34。"},                    # 自写金额
    {**MODEL_DRAFT, "lede": "这周花了一百多块。"},                    # 中文写的金额
    {**MODEL_DRAFT, "lede": "比上周多了百分之二十。"},                # 中文写的百分比
    {**MODEL_DRAFT, "lede": "本期一共花了 {{net}}。"},               # 说不清时间的“本期”
    {**MODEL_DRAFT, "lede": "比上期多花了 {{net}}。"},
    {**MODEL_DRAFT, "sections": [{"slot": "spending", "heading": "这期花了多少", "body": "{{net}}。"}]},
    {**MODEL_DRAFT, "lede": "比上周多了 20%。"},                       # 自写百分比
    {**MODEL_DRAFT, "lede": "这周花了 {{total}}。"},                   # 未知占位符
    {**MODEL_DRAFT, "sections": [{"slot": "closing", "heading": "最后", "body": "下周见。"}]},  # 缺少 spending
    {**MODEL_DRAFT, "sections": MODEL_DRAFT["sections"] * 2},          # 槽位重复
    {**MODEL_DRAFT, "lede": "很长" * 90},                                # 超长
])
def test_render_strict_rejects(bad):
    facts, _, _ = facts_for(make_raw([spend("2026-03-02", 1_234, "合成店")]))
    with pytest.raises(BriefInvalid):
        render(bad, facts, strict=True)


def test_watch_section_required_when_alerts():
    facts, _, alerts = facts_for(make_raw([spend("2026-03-03", 30_000, "合成家电")]))
    assert alerts
    with pytest.raises(BriefInvalid):
        render(MODEL_DRAFT, facts, strict=True)


def fake_llm(content=None, status=200, raw=None, sink=None):
    def handler(request):
        if sink is not None:
            sink.append(json.loads(request.content))
        if raw is not None:
            return httpx.Response(status, text=raw)
        return httpx.Response(status, json={"choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}]})
    return OpenAICompatProvider("https://llm.example.test/v1", "test-key", "fake-model", transport=httpx.MockTransport(handler))


def test_provider_sends_only_facts():
    sink = []
    facts, _, _ = facts_for(make_raw([spend("2026-03-02", 1_234, "合成店")]))
    assert fake_llm(MODEL_DRAFT, sink=sink).write(facts) == MODEL_DRAFT
    body = json.dumps(sink[0], ensure_ascii=False)
    assert sink[0]["response_format"] == {"type": "json_object"} and sink[0]["model"] == "fake-model"
    for secret in ("合成银行", "chk", "card", "c1", "test-v1"):   # 机构名、账户 id、连接 id、版本 id 都不发
        assert f'"{secret}"' not in body and secret not in sink[0]["messages"][1]["content"]


# ---------- 作业：HTTP ----------

def demo_app(tmp_path, **overrides):
    url = f"sqlite:///{tmp_path / 'r.sqlite'}"
    migrate(url)
    settings = Settings(database_url=url, demo_mode=True, serverless=True, **overrides)
    app = create_app(settings)
    with app.state.Session() as db:
        ensure_user(db, DEMO_USER_ID, "test")
        publish_snapshot(db, DEMO_USER_ID, snapshot_from_dict(demo_raw()), Rules())
        db.commit()
    return app, TestClient(app)


def post(client, path, key, body=None):
    return client.post(f"/api/v1{path}", json={} if body is None else body, headers={"Idempotency-Key": key})


def validate_job(job):
    check_contract.validate({"$ref": "#/components/schemas/ReportJob"}, job)
    return job


def test_plan_authorize_draft_approve_and_revision(tmp_path):
    app, c = demo_app(tmp_path)
    jobs = c.get("/api/v1/report-jobs").json()["jobs"]
    # 合成数据的周报期已有冻结报告，不重复建 Plan；只建 2 月月报
    assert [(j["kind"], j["period"], j["status"]) for j in jobs] == [
        ("monthly", {"from": "2026-02-01", "through": "2026-02-28"}, "plan_pending")]
    job = validate_job(jobs[0])
    assert job["draft"] is None and job["plan"]["expectedCoverage"] == "complete" and "规则模板" in job["plan"]["method"]
    assert c.get("/api/v1/report-jobs").json()["jobs"] == jobs   # 再读不重复创建

    r = post(c, f"/report-jobs/{job['id']}/approve", "early")
    assert r.status_code == 409 and r.json()["code"] == "INVALID_STATE"
    assert post(c, f"/report-jobs/{job['id']}/authorize", "a1", {"x": 1}).status_code == 400

    r = post(c, f"/report-jobs/{job['id']}/authorize", "a1")
    assert r.status_code == 202 and r.json()["status"] == "generating"
    assert post(c, f"/report-jobs/{job['id']}/authorize", "a1").json() == r.json()   # 幂等重放
    draft = validate_job(c.get(f"/api/v1/report-jobs/{job['id']}").json())
    assert draft["status"] == "draft" and draft["draft"]["brief"]["generator"] == {"kind": "rules", "model": None}
    assert draft["draft"]["version"] == "demo-2026-03-06-v1@2026-02-28" and draft["draft"]["checks"]

    r = post(c, f"/report-jobs/{job['id']}/approve", "p1")
    frozen = validate_job(r.json())
    assert r.status_code == 200 and frozen["status"] == "frozen" and frozen["reportId"].startswith("m-20260228-r1-")
    assert post(c, f"/report-jobs/{job['id']}/approve", "p1").json() == frozen        # 幂等重放
    assert post(c, f"/report-jobs/{job['id']}/approve", "p2").status_code == 409     # 已冻结不能再验收

    report = c.get(f"/api/v1/reports/{frozen['reportId']}").json()
    check_contract.validate({"$ref": "#/components/schemas/Report"}, report)
    assert report["header"]["version"] == report["dashboard"]["version"] == report["subscriptions"]["version"]
    assert report["header"]["period"] == report["dashboard"]["month"]["period"] == job["period"]
    assert report["brief"] == draft["draft"]["brief"] and report["header"]["alertCount"] == len(report["alerts"])
    assert report["header"]["title"] == report["brief"]["title"]
    assert report["dashboard"]["month"]["personalNetCents"] == 17_250 and "$172.50" in report["brief"]["lede"]
    assert re.fullmatch(r"2026 年 2 月账目 · \d+ 月 \d+ 日生成", report["brief"]["title"])

    # 再次放行同一期 → 新草稿 → 验收得到修订 2、新 ID；旧报告内容不变
    post(c, f"/report-jobs/{job['id']}/authorize", "a2")
    second = post(c, f"/report-jobs/{job['id']}/approve", "p3").json()
    assert second["reportId"].startswith("m-20260228-r2-") and second["reportId"] != frozen["reportId"]
    assert c.get(f"/api/v1/reports/{frozen['reportId']}").json() == report
    ids = [h["id"] for h in c.get("/api/v1/reports").json()["reports"]]
    assert ids.index(second["reportId"]) < ids.index(frozen["reportId"])

    with app.state.Session() as db:
        actions = [a.action for a in db.scalars(select(AuditLog).where(AuditLog.action.like("report.%")).order_by(AuditLog.id))]
    assert actions == ["report.plan", "report.authorize", "report.draft", "report.approve",
                       "report.authorize", "report.draft", "report.approve"]


def test_model_brief_used_when_valid_and_falls_back_otherwise(tmp_path):
    app, c = demo_app(tmp_path)
    valid = {"title": "{{period}}的账本", "lede": "这个月一共花了 {{net}}。",
             "sections": [{"slot": "spending", "heading": "花了多少", "body": "{{net}}，{{change}}。"}]}
    app.state.llm_provider = fake_llm(valid)
    job = c.get("/api/v1/report-jobs").json()["jobs"][0]
    post(c, f"/report-jobs/{job['id']}/authorize", "a1")
    d = c.get(f"/api/v1/report-jobs/{job['id']}").json()
    # {{change}} 不在事实表的数值里（只在说明里）→ 未知占位符 → 规则稿
    assert d["draft"]["brief"]["generator"]["kind"] == "rules" and "模型稿未采用" in d["message"]

    valid["sections"][0]["body"] = "本人净消费 {{net}}，花得最多的是{{cat_1}}。"
    app.state.llm_provider = fake_llm(valid)
    post(c, f"/report-jobs/{job['id']}/authorize", "a2")
    d = c.get(f"/api/v1/report-jobs/{job['id']}").json()
    assert d["draft"]["brief"]["generator"] == {"kind": "model", "model": "fake-model"}
    assert d["draft"]["brief"]["lede"] == "这个月一共花了 $172.50。"

    for provider in (fake_llm(status=500, raw="boom"), fake_llm(raw="not json")):
        app.state.llm_provider = provider
        post(c, f"/report-jobs/{job['id']}/authorize", f"k-{id(provider)}")
        d = c.get(f"/api/v1/report-jobs/{job['id']}").json()
        assert d["status"] == "draft" and d["draft"]["brief"]["generator"]["kind"] == "rules"


def test_snapshot_user_without_source_is_check_failed(tmp_path):
    url = f"sqlite:///{tmp_path / 's.sqlite'}"
    migrate(url)
    app = create_app(Settings(database_url=url, serverless=True))
    with app.state.Session() as db:
        ensure_user(db, "u1", "test")
        publish_snapshot(db, "u1", snapshot_from_dict(make_raw([spend("2026-03-02", 100, "x")])), Rules())
        report_jobs.ensure_plans(db, "u1", date(2026, 3, 7), app.state.settings)
        job = db.scalars(select(ReportJob).where(ReportJob.kind == "weekly")).one()
        report_jobs.authorize(db, "u1", job.id, datetime.now(timezone.utc))
        db.commit()
    status = report_jobs.generate(app.state.Session, app.state.settings, job.id)
    assert status == "check_failed"
    with app.state.Session() as db:
        assert db.get(ReportJob, job.id).message.startswith("试跑未通过")


def test_stale_generating_becomes_check_failed(tmp_path):
    app, c = demo_app(tmp_path)
    job = c.get("/api/v1/report-jobs").json()["jobs"][0]
    with app.state.Session() as db:
        row = db.get(ReportJob, job["id"])
        row.status = "generating"
        db.commit()
        db.execute(ReportJob.__table__.update().values(updated_at=datetime.now(timezone.utc) - timedelta(minutes=11)))
        db.commit()
    assert c.get(f"/api/v1/report-jobs/{job['id']}").json()["status"] == "check_failed"


def test_ensure_plans_supersedes_older_unauthorized_plan(tmp_path):
    app, _ = demo_app(tmp_path)
    with app.state.Session() as db:
        first = report_jobs.ensure_plans(db, DEMO_USER_ID, date(2026, 3, 14), app.state.settings)
        assert [j.kind for j in first] == ["weekly", "monthly"]
        assert report_jobs.ensure_plans(db, DEMO_USER_ID, date(2026, 3, 15), app.state.settings) == []
        report_jobs.ensure_plans(db, DEMO_USER_ID, date(2026, 3, 21), app.state.settings)
        weekly = db.scalars(select(ReportJob).where(ReportJob.kind == "weekly").order_by(ReportJob.period_through)).all()
        assert [w.status for w in weekly] == ["superseded", "plan_pending"]


def test_cron_requires_secret_and_is_idempotent(tmp_path):
    app, c = demo_app(tmp_path, cron_secret="cron-secret-synthetic")
    assert c.get("/internal/cron/reports").status_code == 401
    assert c.get("/internal/cron/reports", headers={"Authorization": "Bearer wrong"}).status_code == 401
    ok = c.get("/internal/cron/reports", headers={"Authorization": "Bearer cron-secret-synthetic"})
    assert ok.status_code == 200 and ok.json()["created"] == 2 and "no-store" in ok.headers["Cache-Control"]
    again = c.get("/internal/cron/reports", headers={"Authorization": "Bearer cron-secret-synthetic"})
    assert again.json()["created"] == 0
    with app.state.Session() as db:
        assert db.scalars(select(FrozenReport)).all()[0].id == "demo-w-20260306-r1"   # 定时任务不冻结任何报告


def test_cron_disabled_without_secret(tmp_path):
    _, c = demo_app(tmp_path)
    assert c.get("/internal/cron/reports", headers={"Authorization": "Bearer "}).status_code == 401


def test_deepseek_key_alone_configures_provider(monkeypatch):
    for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic")
    s = Settings.from_env()
    assert (s.llm_base_url, s.llm_api_key, s.llm_model) == ("https://api.deepseek.com", "synthetic", "deepseek-v4-pro")
    assert s.llm_reasoning_effort == "low" and s.report_address == "先生"
    monkeypatch.setenv("LLM_MODEL", "deepseek-flash")
    monkeypatch.setenv("REPORT_ADDRESS", "小姐")
    s = Settings.from_env()
    assert s.llm_model == "deepseek-flash" and s.report_address == "小姐"
    monkeypatch.delenv("LLM_MODEL")
    monkeypatch.delenv("REPORT_ADDRESS")
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert Settings.from_env().llm_api_key is None


# ---------- 已连接银行：放行时先同步 ----------

def test_connected_user_syncs_then_drafts(tmp_path):
    from finance_api.crypto import TokenVault, generate_key
    from finance_api.plaid_service import sandbox_link
    from fake_plaid import FakePlaid, ptx

    now = datetime(2026, 3, 7, 18, 0, tzinfo=timezone.utc)
    url = f"sqlite:///{tmp_path / 'p.sqlite'}"
    migrate(url)
    settings = Settings(database_url=url, plaid_client_id="client-id-synthetic", plaid_secret="proxy-injected",
                        token_encryption_key=generate_key(), serverless=True)
    app = create_app(settings)
    fake = FakePlaid()
    fake.update_status = "HISTORICAL_UPDATE_COMPLETE"
    app.state.plaid_client = fake.client()
    fake.push(added=[ptx("old", 1.00, "2026-02-20"), ptx("chk0", 1.00, "2026-02-20", account="acc-chk",
                                                         detailed="TRANSFER_IN_DEPOSIT", name="合成存款")])
    with app.state.Session() as db:
        ensure_user(db, "owner", "owner")
        sandbox_link(db, app.state.plaid_client, TokenVault(settings.token_encryption_key), settings, "owner",
                     "ins_109508", None, None, now=now)
        report_jobs.ensure_plans(db, "owner", date(2026, 3, 7), settings)
        job = db.scalars(select(ReportJob).where(ReportJob.kind == "weekly")).one()
        report_jobs.authorize(db, "owner", job.id, now)
        db.commit()
    # 放行之后银行才出现的新交易：生成时先同步，所以会进入草稿
    fake.push(added=[ptx("big", 350.00, "2026-03-03", name="合成家电")])
    status = report_jobs.generate(app.state.Session, settings, job.id, plaid_client=app.state.plaid_client, now=lambda: now)
    assert status == "draft"
    with app.state.Session() as db:
        draft = db.get(ReportJob, job.id).draft
    assert draft["version"].startswith("connected-2026-03-06-")
    assert [a["kind"] for a in draft["alerts"]] == ["large_charge"] and draft["alerts"][0]["amountCents"] == 35_000
    assert draft["brief"]["title"] == "2 月 28 日（周六）到 3 月 6 日（周五）账目 · 3 月 7 日生成"
    assert "$350.00" in json.dumps(draft["brief"], ensure_ascii=False)


def test_rules_brief_speaks_like_a_butler_without_vague_periods():
    hist = [spend("2026-02-23", 5_000, "合成餐厅", "dining")]
    raw = make_raw(hist + [spend("2026-03-02", 1_234, "合成店"), spend("2026-03-03", 30_000, "合成家电"),
                           spend("2026-03-04", 2_000, "合成餐厅", "dining")], coverage=("2026-01-01", None))
    snap = snapshot_from_dict(raw)
    d, view = build_dashboard(snap, Rules())
    alerts = build_alerts(view, WEEK)
    facts = build_facts(view, d, build_subscriptions(view), WEEK, alerts, view.totals(date(2026, 2, 21), date(2026, 2, 27)))
    brief = render(rules_draft(facts), facts, strict=False)
    text = json.dumps(brief, ensure_ascii=False)
    assert brief["lede"].startswith("先生，这周一共花了 $332.34")
    assert "期" not in text.replace("日期", "")
    assert "上周这一类是 $0.00" in text and "单笔最大的是 3 月 3 日（周二）在合成家电的 $300.00" in text
    assert "就这些，先生。下周我再来跟您汇报。" in text
    # 规则稿本身也能通过模型稿的严格校验（除了服务端填入的数字）
    render(rules_draft(facts), facts, strict=True)
    assert all("本期" not in a["text"] for a in alerts)


def test_prompt_carries_persona_address_and_bans():
    facts, _, _ = facts_for(make_raw([spend("2026-03-02", 1_234, "合成店")]))
    facts["context"]["address"] = "小姐"
    from finance_api.reports.llm import build_messages
    system = build_messages(facts)[0]["content"]
    assert "阿尔弗雷德" in system and "小姐" in system and "先生" not in system
    for banned in ("总的来说", "值得注意的是", "本期", "百分之"):
        assert banned in system
    assert "{{net}}" in system and "这周" in system and "上周" in system


def test_provider_retries_blank_content_once_and_sends_effort():
    calls = []
    def handler(request):
        calls.append(json.loads(request.content))
        content = "  " if len(calls) == 1 else json.dumps(MODEL_DRAFT, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
    provider = OpenAICompatProvider("https://llm.example.test", "k", "deepseek-v4-pro", reasoning_effort="low",
                                    transport=httpx.MockTransport(handler))
    facts, _, _ = facts_for(make_raw([spend("2026-03-02", 1_234, "合成店")]))
    assert provider.write(facts) == MODEL_DRAFT and len(calls) == 2
    assert calls[0]["reasoning_effort"] == "low" and calls[0]["max_tokens"] == 4000
    # 没有配置思考强度时不发送该字段（其他 OpenAI 兼容服务可能不认）
    plain = OpenAICompatProvider("https://llm.example.test", "k", "m", transport=httpx.MockTransport(handler))
    calls.clear()
    plain.write(facts)
    assert "reasoning_effort" not in calls[0]


def test_formal_titles_with_weekdays_and_model_title_ignored():
    from finance_api.reports.brief import report_title
    assert report_title(Period("weekly", date(2026, 11, 7), date(2026, 11, 13))) == "11 月 7 日（周六）到 13 日（周五）账目"
    assert report_title(Period("weekly", date(2026, 10, 31), date(2026, 11, 6))) == "10 月 31 日（周六）到 11 月 6 日（周五）账目"
    assert report_title(Period("weekly", date(2026, 12, 26), date(2027, 1, 1))) == \
        "2026 年 12 月 26 日（周六）到 2027 年 1 月 1 日（周五）账目"
    assert report_title(Period("monthly", date(2026, 10, 1), date(2026, 10, 31))) == "2026 年 10 月账目"
    facts, _, _ = facts_for(make_raw([spend("2026-03-02", 1_234, "合成店")]))
    brief = render({**MODEL_DRAFT, "title": "模型自己起的标题 $99"}, facts, strict=True)
    assert brief["title"] == "2 月 28 日（周六）到 3 月 6 日（周五）账目"


def test_titles_carry_generation_date_and_month_to_date():
    from finance_api.reports.brief import report_title
    assert report_title(Period("weekly", date(2026, 11, 12), date(2026, 11, 18)), date(2026, 11, 19)) == \
        "11 月 12 日（周四）到 18 日（周三）账目 · 11 月 19 日生成"
    assert report_title(Period("monthly", date(2026, 11, 1), date(2026, 11, 18)), date(2026, 11, 19)) == \
        "11 月 1 日（周日）到 18 日（周三）账目（本月至今） · 11 月 19 日生成"
    assert report_title(Period("monthly", date(2026, 10, 1), date(2026, 10, 31)), date(2026, 11, 1)) == \
        "2026 年 10 月账目 · 11 月 1 日生成"


def test_quick_period_ranges():
    assert report_jobs.quick_period("last7", date(2026, 11, 19)) == Period("weekly", date(2026, 11, 12), date(2026, 11, 18))
    assert report_jobs.quick_period("month_to_date", date(2026, 11, 19)) == Period("monthly", date(2026, 11, 1), date(2026, 11, 18))
    assert report_jobs.quick_period("month_to_date", date(2026, 12, 1)) == Period("monthly", date(2026, 11, 1), date(2026, 11, 30))


def test_quick_report_creates_and_reuses_job(tmp_path, monkeypatch):
    app, c = demo_app(tmp_path)
    # 演示数据截至 2026-03-06：把“今天”固定在 3 月 7 日，近 7 天 = 2/28–3/6
    monkeypatch.setattr(report_jobs, "pt_today", lambda now: date(2026, 3, 7))
    assert post(c, "/report-jobs", "q0", {"range": "yesterday"}).status_code == 400
    assert post(c, "/report-jobs", "q0", {"range": "last7", "x": 1}).status_code == 400
    r = post(c, "/report-jobs", "q1", {"range": "last7"})
    assert r.status_code == 202
    job = c.get(f"/api/v1/report-jobs/{r.json()['id']}").json()
    assert job["status"] == "draft" and job["period"] == {"from": "2026-02-28", "through": "2026-03-06"}
    assert job["draft"]["brief"]["title"] == "2 月 28 日（周六）到 3 月 6 日（周五）账目 · 3 月 7 日生成"
    assert post(c, "/report-jobs", "q1", {"range": "last7"}).json() == r.json()       # 幂等重放
    again = post(c, "/report-jobs", "q2", {"range": "last7"}).json()                     # 同一日期范围复用作业
    assert again["id"] == job["id"]
    m = post(c, "/report-jobs", "q3", {"range": "month_to_date"}).json()
    mjob = c.get(f"/api/v1/report-jobs/{m['id']}").json()
    assert mjob["period"] == {"from": "2026-03-01", "through": "2026-03-06"} and "这个月还没结束" in mjob["message"]
    assert "（本月至今）" in mjob["draft"]["brief"]["title"]
    with app.state.Session() as db:
        assert db.scalars(select(AuditLog).where(AuditLog.action == "report.quick")).all()


# ---------- OpenAI 首选，DeepSeek 备选 ----------

def fake_responses(content=None, status=200, sink=None, payload=None, name="gpt-test"):
    from finance_api.reports.llm import OpenAIResponsesProvider
    def handler(request):
        assert request.url.path.endswith("/responses")
        if sink is not None:
            sink.append(json.loads(request.content))
        if payload is not None:
            return httpx.Response(status, json=payload)
        text = json.dumps(content, ensure_ascii=False)
        return httpx.Response(status, json={"status": "completed", "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "content": [{"type": "output_text", "text": text}]}]})
    return OpenAIResponsesProvider("https://openai.example.test/v1", "test-key", name, reasoning_effort="low",
                                   transport=httpx.MockTransport(handler))


def test_responses_provider_body_and_parsing():
    sink = []
    facts, _, _ = facts_for(make_raw([spend("2026-03-02", 1_234, "合成店")]))
    assert fake_responses(MODEL_DRAFT, sink=sink).write(facts) == MODEL_DRAFT
    body = sink[0]
    assert body["model"] == "gpt-test" and body["reasoning"] == {"effort": "low"}
    assert body["text"] == {"format": {"type": "json_object"}} and body["max_output_tokens"] == 4000
    assert body["store"] is False and "阿尔弗雷德" in body["instructions"]
    assert "json" in body["input"][0]["content"]   # JSON 模式要求输入里出现 json
    for secret in ("合成银行", "chk", "card", "c1", "test-v1"):
        assert f'"{secret}"' not in body["input"][0]["content"]
    # 没写完（输出 token 用尽）→ 不可用
    cut = fake_responses(payload={"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
                                  "output": []})
    with pytest.raises(LlmUnavailable, match="max_output_tokens"):
        cut.write(facts)


def test_openai_failure_falls_back_to_deepseek_then_rules(tmp_path):
    app, c = demo_app(tmp_path)
    good = {"lede": "这个月一共花了 {{net}}。",
            "sections": [{"slot": "spending", "heading": "花了多少", "body": "本人净消费 {{net}}，花得最多的是{{cat_1}}。"}]}
    bad = {"lede": "这个月花了 $1。", "sections": [{"slot": "spending", "heading": "花了多少", "body": "{{net}}"}]}
    job = c.get("/api/v1/report-jobs").json()["jobs"][0]

    app.state.llm_provider = [fake_responses(good), fake_llm(good)]
    post(c, f"/report-jobs/{job['id']}/authorize", "o1")
    d = c.get(f"/api/v1/report-jobs/{job['id']}").json()
    assert d["draft"]["brief"]["generator"] == {"kind": "model", "model": "gpt-test"}
    assert "模型稿未采用" not in d["message"]

    # OpenAI 报错 → DeepSeek 写；OpenAI 稿自己写了数字 → 同样换 DeepSeek
    for first in (fake_responses(status=429, payload={"error": "rate"}), fake_responses(bad)):
        app.state.llm_provider = [first, fake_llm(good)]
        post(c, f"/report-jobs/{job['id']}/authorize", f"o-{id(first)}")
        d = c.get(f"/api/v1/report-jobs/{job['id']}").json()
        assert d["draft"]["brief"]["generator"] == {"kind": "model", "model": "fake-model"}
        assert "gpt-test" in d["message"] and "由 fake-model 撰写" in d["message"]

    app.state.llm_provider = [fake_responses(status=500, payload={}), fake_llm(status=500, raw="boom")]
    post(c, f"/report-jobs/{job['id']}/authorize", "o3")
    d = c.get(f"/api/v1/report-jobs/{job['id']}").json()
    assert d["draft"]["brief"]["generator"]["kind"] == "rules" and "已改用规则稿" in d["message"]


def test_openai_report_daily_cap_falls_back_to_deepseek(tmp_path):
    app, c = demo_app(tmp_path, ai_daily_report=1)
    good = {"lede": "这个月一共花了 {{net}}。",
            "sections": [{"slot": "spending", "heading": "花了多少", "body": "本人净消费 {{net}}。"}]}
    job = c.get("/api/v1/report-jobs").json()["jobs"][0]
    sink = []
    app.state.llm_provider = [fake_responses(good, sink=sink), fake_llm(good)]
    post(c, f"/report-jobs/{job['id']}/authorize", "cap-1")
    assert c.get(f"/api/v1/report-jobs/{job['id']}").json()["draft"]["brief"]["generator"]["model"] == "gpt-test"
    post(c, f"/report-jobs/{job['id']}/authorize", "cap-2")
    d = c.get(f"/api/v1/report-jobs/{job['id']}").json()
    assert len(sink) == 1                                            # 第二次没有调用 OpenAI
    assert d["draft"]["brief"]["generator"]["model"] == "fake-model" and "额度已用完" in d["message"]


def test_no_call_when_deadline_nearly_spent():
    import time as _time
    calls = []
    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
    provider = OpenAICompatProvider("https://llm.example.test", "k", "m", transport=httpx.MockTransport(handler))
    facts, _, _ = facts_for(make_raw([spend("2026-03-02", 1_234, "合成店")]))
    with pytest.raises(LlmUnavailable, match="剩余时间不足"):
        provider.write(facts, deadline=_time.monotonic() + 3)
    assert calls == []


def test_openai_key_configures_primary_and_deepseek_stays_fallback(monkeypatch):
    from finance_api.reports.llm import OpenAICompatProvider as Compat, OpenAIResponsesProvider, providers_from_settings
    for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "OPENAI_API_KEY", "OPENAI_MODEL",
                 "OPENAI_REASONING_EFFORT", "DEEPSEEK_API_KEY", "NEON_AI_GATEWAY_TOKEN", "NEON_AI_GATEWAY_BASE_URL", "NEON_AI_GATEWAY_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API", "synthetic-openai")   # Vercel 里用的变量名
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-deepseek")
    s = Settings.from_env()
    assert (s.openai_api_key, s.openai_model, s.openai_reasoning_effort) == ("synthetic-openai", "gpt-6.2-sol", "low")
    chain = providers_from_settings(s)
    assert [type(p) for p in chain] == [OpenAIResponsesProvider, Compat]
    assert [p.name for p in chain] == ["gpt-6.2-sol", "deepseek-v4-pro"]
    assert chain[0].base_url == "https://api.openai.com/v1"
    monkeypatch.setenv("OPENAI_MODEL", "gpt-6.1-terra")
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert [p.name for p in providers_from_settings(Settings.from_env())] == ["gpt-6.1-terra"]
    monkeypatch.delenv("OPENAI_API")
    assert providers_from_settings(Settings.from_env()) == []


def test_cron_auto_generates_one_draft_and_emails_it(tmp_path, monkeypatch):
    from finance_api.reports import periods
    monkeypatch.setattr(periods, "pt_today", lambda now=None: date(2026, 3, 7))   # 让到期周期落在合成数据里
    app, c = demo_app(tmp_path, cron_secret="cron-secret-synthetic", report_auto_generate=True,
                      owner_email="owner@example.test", app_base_url="https://site.example.test")
    sent = []
    class FakeMailer:
        def send(self, to, subject, text):
            sent.append((to, subject, text))
            return True
    app.state.mailer = FakeMailer()
    auth = {"Authorization": "Bearer cron-secret-synthetic"}
    first = c.get("/internal/cron/reports", headers=auth).json()
    assert first == {"created": 1, "generated": 1, "emailed": 1}   # 已冻结的周报不再建；月报自动生成并发信
    to, subject, text = sent[0]
    assert to == "owner@example.test" and subject.endswith("生成") and subject in text
    assert "https://site.example.test/#reports" in text and "$" in text
    jobs = c.get("/api/v1/report-jobs").json()["jobs"]
    assert [j["status"] for j in jobs if j["status"] != "superseded"] == ["draft"]   # 只到草稿，不自动冻结
    assert c.get("/internal/cron/reports", headers=auth).json() == {"created": 0, "generated": 0, "emailed": 0}
    with app.state.Session() as db:
        audits = [a.detail for a in db.scalars(select(AuditLog).where(AuditLog.action == "report.authorize"))]
        assert all(a.get("auto") for a in audits)


def test_neon_ai_gateway_routes_openai_calls_through_neon(monkeypatch):
    """配了 Neon AI Gateway：同样的 Responses API 改走分支网关的 /openai/v1，模型换成 Neon 目录写法；删掉就回到直连。"""
    from finance_api.reports.llm import providers_from_settings
    for name in ("OPENAI_API_KEY", "OPENAI_MODEL", "OPENAI_BASE_URL", "NEON_AI_GATEWAY_MODEL", "DEEPSEEK_API_KEY",
                 "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API", "synthetic-openai")
    monkeypatch.setenv("NEON_AI_GATEWAY_TOKEN", "synthetic-neon")
    monkeypatch.setenv("NEON_AI_GATEWAY_BASE_URL", "gw.example.test/")   # 没写 https:// 也认
    s = Settings.from_env()
    assert (s.openai_api_key, s.openai_model, s.openai_base_url) == (
        "synthetic-neon", "gpt-6-2-sol", "https://gw.example.test/openai/v1")
    assert providers_from_settings(s)[0].base_url == "https://gw.example.test/openai/v1"
    monkeypatch.setenv("NEON_AI_GATEWAY_MODEL", "gpt-5-mini")
    assert Settings.from_env().openai_model == "gpt-5-mini"
    monkeypatch.delenv("NEON_AI_GATEWAY_BASE_URL")   # 只有令牌、没有地址：不切换
    s = Settings.from_env()
    assert (s.openai_api_key, s.openai_model, s.openai_base_url) == (
        "synthetic-openai", "gpt-6.2-sol", "https://api.openai.com/v1")
