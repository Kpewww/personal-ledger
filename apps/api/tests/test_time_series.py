"""时间、同期与覆盖：PT 午夜/夏令时、仅日期、跨年 1 月、闰年/短月、缺历史、真实零与未知。"""
from datetime import date

from finance_api.ledger.engine import build_dashboard
from finance_api.ledger.model import snapshot_from_dict
from finance_api.ledger.rules import Rules
from finance_api.ledger.checks import verify
from finance_api.timeutil import posted_date

from conftest import make_raw


def dash(raw):
    d, view = build_dashboard(snapshot_from_dict(raw), Rules())
    verify(d, view)
    return d


def series(d, option_id):
    opt = next(o for o in d["spending"]["options"] if o["id"] == option_id)
    s = next((s for s in d["spending"]["series"] if s["id"] == opt["seriesId"]), None)
    return opt, s


def test_pt_conversion_midnight_and_dst():
    assert posted_date("2026-03-08T07:30:00Z", None) == date(2026, 3, 7)   # PST：23:30 前一日
    assert posted_date("2026-03-08T08:30:00Z", None) == date(2026, 3, 8)   # PST 00:30
    assert posted_date("2026-03-09T06:30:00Z", None) == date(2026, 3, 8)   # 夏令时 PDT −7
    assert posted_date("2026-11-01T07:30:00Z", None) == date(2026, 11, 1)  # 回拨当日 PDT 00:30
    assert posted_date("2026-03-01T00:15:00-08:00", None) == date(2026, 3, 1)
    assert posted_date(None, "2026-03-01") == date(2026, 3, 1)             # 仅日期保留原日
    assert posted_date("2026-03-01T23:00:00", None) == date(2026, 3, 1)   # 无时区不换算
    assert posted_date(None, None) is None


def test_week_crossing_month_start():
    d = dash(make_raw([
        {"postedOn": "2026-02-27", "amountCents": 100, "category": "dining", "channel": "card"},
        {"postedOn": "2026-02-28", "amountCents": 200, "category": "dining", "channel": "card"},
        {"postedOn": "2026-03-02", "amountCents": 400, "category": "dining", "channel": "card"},
    ], cutoff="2026-03-05"))
    assert d["week"]["period"] == {"from": "2026-02-27", "through": "2026-03-05"}
    assert d["week"]["personalNetCents"] == 700 and d["month"]["personalNetCents"] == 400


def test_january_report_uses_previous_year_january_and_december():
    txs = [{"postedOn": f"2025-{m:02d}-01", "amountCents": 100 * m, "category": "dining", "channel": "card"} for m in range(1, 13)]
    txs.append({"postedOn": "2026-01-02", "amountCents": 50, "category": "dining", "channel": "card"})
    d = dash(make_raw(txs, cutoff="2026-01-03", coverage=("2025-01-01", None)))
    opt, s = series(d, "previous")
    assert s["sourceMonths"] == ["2025-12"] and s["points"][0]["cumulativeCents"] == 1200
    opt, s = series(d, "january")
    assert s["sourceMonths"] == ["2025-01"] and s["points"][0]["cumulativeCents"] == 100
    # 报告年 2026 的 1–12 月：1 月为报告当月，其余尚未到
    reasons = {o["id"]: o["unavailableReason"] for o in d["spending"]["options"] if o["id"].startswith("2026-")}
    assert reasons["2026-01"] == "报告当月" and reasons["2026-02"] == "报告时尚未到该月"
    avg_opt, avg = series(d, "historical_mean")
    assert len(avg["sourceMonths"]) == 12 and avg["points"][0]["sampleCount"] == 12


def test_short_month_and_leap_year_comparisons():
    d = dash(make_raw([], cutoff="2026-03-31", coverage=("2026-01-01", None)))
    opt, feb = series(d, "previous")
    assert len(feb["points"]) == 28 and opt["commonDays"] == 28
    avg_opt, avg = series(d, "historical_mean")
    by_day = {p["day"]: p["sampleCount"] for p in avg["points"]}
    assert by_day[28] == 2 and by_day[29] == 1 and by_day[31] == 1   # 只平均实际有该日的月份
    assert all(p["cumulativeCents"] == 0 for p in avg["points"])      # 已核实的 0 形成水平线

    d = dash(make_raw([], cutoff="2028-03-31", coverage=("2028-02-01", None)))
    opt, feb = series(d, "previous")
    assert len(feb["points"]) == 29


def test_historical_mean_rounds_half_up_per_day():
    d = dash(make_raw([
        {"postedOn": "2026-01-01", "amountCents": 101, "category": "dining", "channel": "card"},
        {"postedOn": "2026-02-01", "amountCents": 100, "category": "dining", "channel": "card"},
    ], cutoff="2026-03-02"))
    _, avg = series(d, "historical_mean")
    assert avg["points"][0]["cumulativeCents"] == 101  # 100.5 → 101
    assert avg["points"][0]["date"] is None


def test_missing_history_month_option_unavailable():
    d = dash(make_raw([], cutoff="2026-03-06", coverage=("2026-02-01", None)))
    opt, _ = series(d, "january")
    assert opt["seriesId"] is None and opt["commonDays"] == 0 and opt["unavailableReason"]
    opt, s = series(d, "previous")
    assert s is not None
    _, avg = series(d, "historical_mean")
    assert avg["sourceMonths"] == ["2026-02"]


def test_partial_coverage_unknown_is_not_zero():
    raw = make_raw([{"postedOn": "2026-03-01", "amountCents": 1000, "category": "dining", "channel": "card"}],
                   cutoff="2026-03-06", coverage=("2026-01-01", "2026-03-03"))
    d = dash(raw)
    assert d["month"]["coverage"] == "partial" and d["month"]["personalNetCents"] == 1000
    cur = d["spending"]["series"][0]["points"]
    assert [p["cumulativeCents"] for p in cur] == [1000, 1000, 1000, None, None, None]
    assert "coverage" in [i["kind"] for i in d["issues"]]


def test_no_coverage_totals_unavailable():
    raw = make_raw([], cutoff="2026-03-06", coverage=("2026-04-01", "2026-04-30"))
    d = dash(raw)
    assert d["month"]["coverage"] == "unavailable" and d["month"]["personalNetCents"] is None
    assert d["spending"]["pieDenominatorCents"] is None


def test_single_day_month():
    d = dash(make_raw([{"postedOn": "2026-03-01", "amountCents": 4200, "category": "dining", "channel": "card"}],
                      cutoff="2026-03-01"))
    cur = d["spending"]["series"][0]["points"]
    assert len(cur) == 1 and cur[0]["cumulativeCents"] == 4200 == d["month"]["personalNetCents"]


def test_full_month_series_for_custom_month_picker():
    raw = make_raw([
        {"postedOn": "2026-01-31", "amountCents": 500, "category": "dining", "channel": "card"},
        {"postedOn": "2026-02-28", "amountCents": 700, "category": "dining", "channel": "card"},
    ], cutoff="2026-03-06", coverage=("2026-01-10", None))
    d = dash(raw)
    refs = {r["month"]: r for r in d["spending"]["monthSeries"]}
    # 1 月从 10 日才有覆盖：1 日起的累计无从得知，整月没有可用值，不进入可选月份（不补 0）
    assert set(refs) == {"2026-02", "2026-03"}
    assert refs["2026-03"] == {"month": "2026-03", "seriesId": d["spending"]["currentSeriesId"],
                               "coverage": "complete", "isReportMonth": True}
    series = {s["id"]: s for s in d["spending"]["series"]}
    assert "full-2026-01" not in series
    feb = series[refs["2026-02"]["seriesId"]]
    assert refs["2026-02"]["coverage"] == "complete" and len(feb["points"]) == 28
    assert feb["points"][-1]["cumulativeCents"] == 700 and feb["points"][-1]["date"] == "2026-02-28"
    # 原同期选项仍引用截断序列（6 天），整月序列不替代它
    prev = next(o for o in d["spending"]["options"] if o["id"] == "previous")
    assert len(series[prev["seriesId"]]["points"]) == 6


def test_leap_february_full_month_has_29_days():
    d = dash(make_raw([], cutoff="2028-03-02", coverage=("2028-02-01", None)))
    ref = next(r for r in d["spending"]["monthSeries"] if r["month"] == "2028-02")
    feb = next(s for s in d["spending"]["series"] if s["id"] == ref["seriesId"])
    assert len(feb["points"]) == 29 and all(p["cumulativeCents"] == 0 for p in feb["points"])
