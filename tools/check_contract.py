"""Verify the synthetic ledger, chart data and HTTP responses against OpenAPI v1."""
import argparse
import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import yaml
from jsonschema import Draft202012Validator, FormatChecker, ValidationError

from mock_api import create_server, example

ROOT = Path(__file__).resolve().parents[1]
SPEC = yaml.safe_load((ROOT / "contracts" / "openapi.yaml").read_text())
CHECKER = FormatChecker()


def validate(schema, value):
    document = {"components": SPEC["components"], **schema}
    Draft202012Validator(document, format_checker=CHECKER).validate(value)


def days_in(period):
    current = date.fromisoformat(period["from"])
    end = date.fromisoformat(period["through"])
    while current <= end:
        yield current
        current += timedelta(days=1)


def reconcile():
    ledger = example("ledger")["entries"]
    dashboard = example("dashboard")
    data = dashboard["spending"]
    for key in ("week", "month"):
        totals = dashboard[key]
        daily = defaultdict(int)
        by_category = defaultdict(int)
        split = 0
        for item in ledger:
            posted = item["postedOn"]
            if not posted or not totals["period"]["from"] <= posted <= totals["period"]["through"]:
                continue
            value = item["amountCents"]
            if item["kind"] == "split":
                split += value
                daily[posted] -= value
            elif item["kind"] in ("spend", "matched_refund"):
                by_category[item["category"]] += value
                daily[posted] += value
        assert sum(by_category.values()) == totals["categoryNetCents"]
        assert split == totals["zelleSplitCents"]
        assert sum(daily.values()) == totals["personalNetCents"]
        recent = {r["date"]: r["personalNetCents"] for r in dashboard.get("recentDays", [])}
        if recent and key == "week":
            # 逐日净消费与近 7 日同一口径：逐日相加等于合计，最后一天是报告日
            assert dashboard["recentDays"][-1]["date"] == dashboard["cutoff"]
            assert sum(recent[d] or 0 for d in recent if totals["period"]["from"] <= d <= totals["period"]["through"]) == totals["personalNetCents"]
            assert all(recent.get(d, 0) == v for d, v in daily.items())
        if key == "month":
            actual = {c["id"]: c["netCents"] for c in data["categories"]}
            assert actual == dict(by_category)
            running = 0
            curve = []
            for d in days_in(totals["period"]):
                running += daily[d.isoformat()]
                curve.append(running)
    for key, totals_key in (("week", "week"), ("year", None)):
        cp = dashboard["categoryPeriods"][key]
        by_category = defaultdict(int)
        for item in ledger:
            posted = item["postedOn"]
            if posted and cp["period"]["from"] <= posted <= cp["period"]["through"] and item["kind"] in ("spend", "matched_refund"):
                by_category[item["category"]] += item["amountCents"]
        values = {c["id"]: c["netCents"] for c in cp["categories"]}
        assert values == dict(by_category), key
        assert cp["pieDenominatorCents"] == sum(max(0, v) for v in values.values())
        assert cp["negativeCategoryNetCents"] == sum(min(0, v) for v in values.values())
        for category in cp["categories"]:
            if category["breakdown"]:
                assert sum(r["netCents"] for r in category["breakdown"]) == category["netCents"]
        if totals_key:
            assert sum(values.values()) == dashboard[totals_key]["categoryNetCents"]
    assert dashboard["categoryPeriods"]["year"]["period"]["from"] == dashboard["cutoff"][:4] + "-01-01"
    for mc in data.get("monthCategories", []):   # 往月：分类合计 = 逐笔合计，且不含报告月
        assert mc["month"] < dashboard["cutoff"][:7]
        items = sum(i["amountCents"] for day in mc["dayItems"] for i in day["items"])
        assert items == sum(c["netCents"] for c in mc["categories"]), mc["month"]
    # 逐日消费明细：每天各项之和 = 账本当天分类净额（支出 + 已配对退款），只列有消费的日期
    by_day = defaultdict(int)
    month = dashboard["month"]["period"]
    for item in ledger:
        if item["postedOn"] and month["from"] <= item["postedOn"] <= month["through"] and item["kind"] in ("spend", "matched_refund"):
            by_day[item["postedOn"]] += item["amountCents"]
    day_items = {d["date"]: sum(i["amountCents"] for i in d["items"]) for d in data.get("dayItems", [])}
    assert day_items == {k: v for k, v in by_day.items() if v or k in day_items}, (day_items, dict(by_day))
    series = {s["id"]: s for s in data["series"]}
    current = series[data["currentSeriesId"]]["points"]
    assert [p["cumulativeCents"] for p in current] == curve
    assert [p["date"] for p in current] == [d.isoformat() for d in days_in(dashboard["month"]["period"])]
    options = {o["id"]: o for o in data["options"]}
    assert len(options) == len(data["options"])
    required = {"previous","january","historical_mean"} | {f"2026-{i:02d}" for i in range(1,13)}
    assert required == set(options) and data["defaultOptionId"] == "previous"
    for opt in options.values():
        if opt["seriesId"] is None:
            assert opt["commonDays"] == 0 and opt["unavailableReason"]
        else:
            assert opt["seriesId"] in series
            assert opt["commonDays"] == min(len(current),len(series[opt["seriesId"]]["points"]))
    # 每条单月历史序列都能由账本逐日重算
    for one in data["series"]:
        if len(one["sourceMonths"]) == 1 and one["id"] != data["currentSeriesId"]:
            daily = defaultdict(int)
            for item in ledger:
                if item["postedOn"] and item["postedOn"].startswith(one["sourceMonths"][0]):
                    if item["kind"] in ("spend", "matched_refund"):
                        daily[item["postedOn"]] += item["amountCents"]
                    elif item["kind"] == "split":
                        daily[item["postedOn"]] -= item["amountCents"]
            running = 0
            for point in one["points"]:
                running += daily[point["date"]]
                assert point["cumulativeCents"] == running, (one["id"], point)
    # 自选月份：每个历史月是完整自然月；报告当月指向本月线（逐日数值已由上面的单月序列检查从账本重算）
    refs = data.get("monthSeries", [])
    assert [r["month"] for r in refs] == sorted(r["month"] for r in refs) and sum(r["isReportMonth"] for r in refs) == 1
    for ref in refs:
        one = series[ref["seriesId"]]
        if ref["isReportMonth"]:
            assert ref["seriesId"] == data["currentSeriesId"] and ref["month"] == dashboard["cutoff"][:7]
            continue
        yy, mm = map(int, ref["month"].split("-"))
        days = (date(yy + (mm == 12), mm % 12 + 1, 1) - timedelta(days=1)).day
        assert [p["day"] for p in one["points"]] == list(range(1, days + 1)), ref
        assert one["sourceMonths"] == [ref["month"]]
    means = series[options["historical_mean"]["seriesId"]]
    month_series = {s["sourceMonths"][0]:s for s in data["series"] if len(s["sourceMonths"]) == 1}
    for point in means["points"]:
        values = [p["cumulativeCents"] for m in means["sourceMonths"]
                  for p in month_series[m]["points"] if p["day"] == point["day"]]
        result = (Decimal(sum(values))/len(values)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        assert point["sampleCount"] == len(values) and point["cumulativeCents"] == result
    for category in data["categories"]:
        if category["breakdown"]:
            assert sum(r["netCents"] for r in category["breakdown"]) == category["netCents"]
    assert data["pieDenominatorCents"] == sum(max(0,v) for v in actual.values())
    assert data["negativeCategoryNetCents"] == sum(min(0,v) for v in actual.values())
    accounts = [a for c in dashboard["connections"] for a in c["accounts"]]
    assert sum(max(0,a["positionCents"]) for a in accounts) == dashboard["assetsCents"]
    assert -sum(min(0,a["positionCents"]) for a in accounts) == dashboard["liabilitiesCents"]
    assert dashboard["assetsCents"]-dashboard["liabilitiesCents"]-dashboard.get("pendingCardChargesCents",0)-dashboard.get("pendingCashChargesCents",0) == dashboard["netWorthCents"]
    cards = [a["positionCents"] for a in accounts if a["kind"] == "credit_card"]
    assert sum(max(0,-v) for v in cards) == dashboard["outstandingCreditCardCents"]
    assert sum(max(0,v) for v in cards) == dashboard["creditOverpaymentCents"]


def check_http(base):
    count = 0
    def call(method, route, expected, *, query="", item_id="", payload=None, key=None, scenario=None, counted=True):
        nonlocal count
        actual_path = route.replace("{id}",item_id)
        headers = {"Content-Type":"application/json"}
        if key: headers["Idempotency-Key"] = key
        if scenario: headers["X-Demo-Scenario"] = scenario
        data = None if payload is None else json.dumps(payload).encode()
        request = Request(base+actual_path+query, data=data, headers=headers, method=method.upper())
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            assert response.status == expected, (route, response.status, expected)
            assert "no-store" in response.headers["Cache-Control"]
            raw = response.read()
        descriptor = SPEC["paths"][route][method]["responses"][str(expected)]
        if "$ref" in descriptor:
            descriptor = SPEC["components"]["responses"][descriptor["$ref"].split("/")[-1]]
        value = json.loads(raw) if raw else None
        if "content" in descriptor:
            validate(descriptor["content"]["application/json"]["schema"],value)
        else:
            assert value is None
        count += counted
        return value

    dashboard = call("get","/dashboard",200)
    if dashboard["sourceMode"] != "demo" or dashboard["version"] != example("dashboard")["version"]:
        raise ValueError("此校验只接受本项目固定的合成数据，已停止后续请求。")
    assert dashboard == example("dashboard")
    version = dashboard["version"]
    subs = call("get","/subscriptions",200,query="?version="+version)
    assert call("get","/dashboard",409,query="?version=gone")["code"] == "VERSION_EXPIRED"
    call("get","/subscriptions",400)
    call("get","/dashboard",401,scenario="signed-out")
    call("get","/dashboard",403,scenario="forbidden")
    index = call("get","/reports",200)
    report_id = index["reports"][0]["id"]
    report = call("get","/reports/{id}",200,item_id=report_id)
    assert subs == example("subscriptions")
    assert report["dashboard"] == dashboard and report["subscriptions"] == subs
    totals = report["dashboard"]["week"]
    assert report["header"]["period"] == totals["period"]
    assert report["header"]["version"] == version == subs["version"]
    call("get","/reports/{id}",404,item_id="unknown")
    sync = {"connectionId":"demo-a"}
    job = call("post","/sync-jobs",202,payload=sync,key="sync1")
    assert call("post","/sync-jobs",202,payload=sync,key="sync1")["id"] == job["id"]
    call("post","/sync-jobs",409,payload={"connectionId":"demo-b"},key="sync1")
    call("post","/sync-jobs",409,payload={"connectionId":"demo-b"},key="new")
    assert call("get","/sync-jobs/{id}",200,item_id=job["id"])["status"] == "no_changes"
    # pull：只取已有数据，不受 canRequestUpdate 限制；未知 mode 为 400
    assert call("post","/sync-jobs",202,payload={"connectionId":"demo-b","mode":"pull"},key="pull1")["status"] in ("queued","running","updated","no_changes")
    call("post","/sync-jobs",400,payload={"connectionId":"demo-a","mode":"now"},key="pull2")
    ask = {"question":example("answer")["question"], "version":version, "reportId":report_id}
    answer = call("post","/analysis/ask",200,payload=ask,key="ask")
    assert call("get","/analyses",200)["analyses"] == []
    call("post","/analysis/ask",503,payload=ask,key="disabled",scenario="ai-unavailable")
    saved = call("post","/analyses",201,payload={"answerId":answer["id"]},key="save")
    assert call("get","/analyses/{id}",200,item_id=saved["id"]) == saved
    chosen = {k:v for k,v in answer.items() if k!="id"}
    chosen["origin"]="chatgpt"
    note = call("post","/analyses",201,payload=chosen,key="bridge")
    assert call("get","/analyses/{id}",200,item_id=note["id"]) == note
    assert len(call("get","/analyses",200)["analyses"]) == 2
    call("delete","/analyses/{id}",204,item_id=note["id"])
    call("get","/analyses/{id}",404,item_id=note["id"])
    check_link(call, version)
    check_session(call, base)
    check_evidence_token(call)
    check_report_jobs(call)
    for e in answer["evidence"]:
        val = dashboard
        for k in e["field"].split("."):
            val = val[k]
        assert val == e["valueCents"] and e["period"] == dashboard["month"]["period"]
    return count


def check_report_jobs(call):
    """Plan → 放行 → 草稿 → 验收冻结。真实服务的放行可能先返回 generating，轮询读取不计入响应数。"""
    import time
    jobs = call("get", "/report-jobs", 200)["jobs"]
    job = next(j for j in jobs if j["status"] == "plan_pending")
    assert job["draft"] is None and job["reportId"] is None
    assert call("post", "/report-jobs/{id}/approve", 409, item_id=job["id"], payload={}, key="rj-early")["code"] == "INVALID_STATE"
    assert call("post", "/report-jobs/{id}/authorize", 400, item_id=job["id"], payload={"note": "x"}, key="rj-bad")["code"] == "BAD_REQUEST"
    started = call("post", "/report-jobs/{id}/authorize", 202, item_id=job["id"], payload={}, key="rj-a")
    assert started["status"] in ("generating", "draft")
    current = call("get", "/report-jobs/{id}", 200, item_id=job["id"])
    for _ in range(100):
        if current["status"] != "generating":
            break
        time.sleep(0.05)
        current = call("get", "/report-jobs/{id}", 200, item_id=job["id"], counted=False)
    assert current["status"] == "draft", current["message"]
    draft = current["draft"]
    frozen = call("post", "/report-jobs/{id}/approve", 200, item_id=job["id"], payload={}, key="rj-p")
    assert frozen["status"] == "frozen" and frozen["reportId"]
    assert call("post", "/report-jobs/{id}/approve", 200, item_id=job["id"], payload={}, key="rj-p") == frozen
    index = call("get", "/reports", 200)["reports"]
    header = next(h for h in index if h["id"] == frozen["reportId"])
    report = call("get", "/reports/{id}", 200, item_id=frozen["reportId"])
    assert report["header"] == header and report["brief"] == draft["brief"] and report["alerts"] == draft["alerts"]
    assert header["alertCount"] == len(report["alerts"]) and header["title"] == report["brief"]["title"]
    assert header["version"] == draft["version"] == report["dashboard"]["version"] == report["subscriptions"]["version"]
    totals = report["dashboard"]["week" if header["kind"] == "weekly" else "month"]
    assert header["period"] == job["period"] == totals["period"]
    # 简报“这期花了多少”里的本人净消费与账本一致
    spending = next(s for s in report["brief"]["sections"] if s["slot"] == "spending")
    cents = totals["personalNetCents"]
    assert f"${cents // 100:,}.{cents % 100:02d}" in spending["body"]
    call("get", "/report-jobs/{id}", 404, item_id="unknown")
    quick = call("post", "/report-jobs", 202, payload={"range": "last7"}, key="rj-q")
    assert quick["status"] in ("generating", "draft", "check_failed") and quick["kind"] == "weekly"
    call("post", "/report-jobs", 400, payload={"range": "yesterday"}, key="rj-q2")


def check_evidence_token(call):
    """收据推送令牌：生成后只在那一次响应里给出令牌和脚本；状态不含令牌；停用后状态回到未配置。"""
    ex = example("evidence-token")
    issued = call("post", "/evidence/token", 201, payload={}, key="et1")
    assert issued["token"] in issued["script"] and issued["endpoint"] in issued["script"]
    status = call("get", "/evidence/token", 200)
    assert status["configured"] is True and issued["token"] not in json.dumps(status)
    for n, case in enumerate(ex["negative"]):
        method, route = case["route"].split(" ")
        kwargs = {"scenario": case["scenario"]} if case.get("scenario") else {"payload": case["body"], "key": f"etn-{n}"}
        assert call(method.lower(), route, case["status"], **kwargs)["code"] == case["code"], case["name"]
    call("delete", "/evidence/token", 204)
    wx = example("widget-token")
    widget_issued = call("post", "/widget/token", 201, payload={}, key="wt1")
    assert widget_issued["endpoint"].endswith("/internal/widget/summary")
    widget_status = call("get", "/widget/token", 200)
    assert widget_status["configured"] is True and widget_issued["token"] not in json.dumps(widget_status)
    for n, case in enumerate(wx["negative"]):
        method, route = case["route"].split(" ")
        kwargs = {"scenario": case["scenario"]} if case.get("scenario") else {"payload": case["body"], "key": f"wtn-{n}"}
        assert call(method.lower(), route, case["status"], **kwargs)["code"] == case["code"], case["name"]
    call("delete", "/widget/token", 204)
    fx = example("friends")
    me = call("get", "/me", 200)
    assert me["role"] in ("owner", "member")
    assert call("post", "/session/register", 401, payload={**fx["register"]["request"], "invite": "not-a-real-invite-code"},
                key="rg1")["code"] == "UNAUTHENTICATED"
    call("post", "/session/register", 400, payload=fx["register"]["negative"][1]["value"], key="rg2")
    call("post", "/me/settings", 200, payload={"aiConsent": True}, key="ms1")
    call("post", "/me/settings", 400, payload=fx["settings"]["negative"][0]["value"], key="ms2")
    assert call("get", "/me/export", 200)["user"]["userId"] == me["userId"]
    call("post", "/me/password", 409, payload=fx["password"]["request"], key="mp1")
    call("post", "/me/delete", 403, payload=fx["delete"]["request"], key="md1")
    call("post", "/me/requests", 400, payload=fx["more"]["request"], key="mr1")
    for method, route in (("get", "/admin/users"), ("get", "/admin/invites"), ("get", "/admin/requests")):
        call(method, route, 403, scenario="forbidden")
    call("post", "/admin/invites", 403, payload={}, key="ai1", scenario="forbidden")
    call("post", "/admin/users/{id}/banks", 403, item_id="m_demo01", payload=fx["bankLimit"]["request"], key="bl1", scenario="forbidden")
    call("post", "/admin/users/{id}/reset-link", 403, item_id="m_demo01", payload={}, key="rl1", scenario="forbidden")
    assert call("post", "/session/reset", 401, payload={**fx["reset"]["request"], "code": "not-a-real-reset-code"},
                key="sr1")["code"] == "UNAUTHENTICATED"
    call("post", "/session/reset", 400, payload=fx["reset"]["negative"][0]["value"], key="sr2")
    ax = example("assistant")
    call("post", "/assistant/messages", 400, payload=ax["negative"][0]["value"], key="as1")
    assert call("post", "/assistant/messages", 503, payload=ax["request"], key="as2",
                scenario="ai-unavailable")["code"] == "AI_UNAVAILABLE"
    sm = example("subscription-mark")
    marked = call("post", "/subscriptions/marks", 200, payload=sm["request"]["stopped"], key="sm1")
    assert marked["mark"]["action"] == "stopped" and marked["mark"]["key"] == "示例月付会员"
    added = call("post", "/subscriptions/marks", 200, payload=sm["request"]["add"], key="sm2")
    assert added["mark"]["cadence"] == "monthly" and added["mark"]["amountCents"] == 2000
    call("post", "/subscriptions/marks", 400, payload=sm["negative"][0]["value"], key="sm3")
    call("delete", "/subscriptions/marks/{id}", 204, item_id="%E7%A4%BA%E4%BE%8B%E6%9C%88%E4%BB%98%E4%BC%9A%E5%91%98")
    assert call("get", "/evidence/token", 200)["configured"] is False


def check_session(call, base):
    """邮箱登录链接：受理不泄露邮箱是否被允许；一次性令牌换会话并签发安全 cookie；退出清除 cookie。"""
    sx = example("session")
    assert call("post", "/session/link", 202, payload=sx["request"]["link"], key="sl1") == sx["responses"]["link"]
    other = call("post", "/session/link", 202, payload={"email": "someone-else@example.com"}, key="sl2")
    assert other == sx["responses"]["link"]          # 与本人邮箱的响应完全相同
    for n, case in enumerate(sx["negative"]):
        method, route = case["route"].split(" ")
        kwargs = {"scenario": case["scenario"]} if case.get("scenario") else {"payload": case["body"], "key": f"sn-{n}"}
        assert call(method.lower(), route, case["status"], **kwargs)["code"] == case["code"], case["name"]
    request = Request(base + "/session/verify", data=json.dumps(sx["request"]["verify"]).encode(), method="POST",
                      headers={"Content-Type": "application/json", "Idempotency-Key": "sv1"})
    with urlopen(request, timeout=3) as response:
        cookie = response.headers["Set-Cookie"] or ""
        body = json.loads(response.read())
        assert response.status == 200
    validate({"$ref": "#/components/schemas/SessionInfo"}, body)
    for flag in ("finance_session=", "HttpOnly", "Secure", "SameSite=Lax", "Path=/"):
        assert flag in cookie, flag
    used = Request(base + "/session/verify", data=json.dumps(sx["request"]["verify"]).encode(), method="POST",
                   headers={"Content-Type": "application/json", "Idempotency-Key": "sv2"})
    try:
        urlopen(used, timeout=3)
        raise AssertionError("登录令牌可以重复使用")
    except HTTPError as error:
        assert error.code == 401
    request = Request(base + "/session/password", data=json.dumps(sx["request"]["password"]).encode(), method="POST",
                      headers={"Content-Type": "application/json", "Idempotency-Key": "sp1"})
    with urlopen(request, timeout=3) as response:
        cookie = response.headers["Set-Cookie"] or ""
        assert response.status == 200
        validate({"$ref": "#/components/schemas/SessionInfo"}, json.loads(response.read()))
    for flag in ("finance_session=", "HttpOnly", "Secure", "SameSite=Lax", "Path=/"):
        assert flag in cookie, flag
    call("get", "/session", 200)
    call("delete", "/session", 204)


def check_examples():
    """新增 Link 契约的正反样例本身要符合 schema。"""
    tokens, results = example("link-token"), example("link-result")
    for case in tokens.values():
        validate({"$ref": "#/components/schemas/LinkTokenRequest"}, case["request"])
        validate({"$ref": "#/components/schemas/LinkToken"}, case["response"])
    for case in results.values():
        validate({"$ref": "#/components/schemas/LinkCompletion"}, case["request"])
        validate({"$ref": "#/components/schemas/LinkResult"}, case["response"])
    assert tokens["create"]["response"]["mode"] == "create" and tokens["update"]["response"]["mode"] == "update"
    sx = example("session")
    validate({"$ref": "#/components/schemas/LoginLinkRequest"}, sx["request"]["link"])
    validate({"$ref": "#/components/schemas/SessionVerifyRequest"}, sx["request"]["verify"])
    validate({"$ref": "#/components/schemas/PasswordLoginRequest"}, sx["request"]["password"])
    ev = example("evidence-token")
    for key in ("status", "statusEmpty"):
        validate({"$ref": "#/components/schemas/EvidenceTokenStatus"}, ev[key])
    validate({"$ref": "#/components/schemas/EvidenceTokenIssued"}, ev["issued"])
    wx = example("widget-token")
    for key in ("status", "statusEmpty"):
        validate({"$ref": "#/components/schemas/WidgetTokenStatus"}, wx[key])
    validate({"$ref": "#/components/schemas/WidgetTokenIssued"}, wx["issued"])
    validate({"$ref": "#/components/schemas/SessionInfo"}, sx["responses"]["passwordSession"])
    validate({"$ref": "#/components/schemas/LoginLinkAccepted"}, sx["responses"]["link"])
    validate({"$ref": "#/components/schemas/SessionInfo"}, sx["responses"]["session"])
    alerts = example("alerts")
    for a in alerts["positive"]:
        validate({"$ref": "#/components/schemas/Alert"}, a)
    assert {a["kind"] for a in alerts["positive"]} == set(SPEC["components"]["schemas"]["Alert"]["properties"]["kind"]["enum"])
    for name, schema, cases in (("Alert", "Alert", alerts["negative"]), ("ReportJobAction", "ReportJobAction", alerts["actionNegative"])):
        for case in cases:
            try:
                validate({"$ref": f"#/components/schemas/{schema}"}, case["value"])
            except ValidationError:
                continue
            raise AssertionError(f"{name} 反例被接受：{case['name']}")
    fx = example("friends")
    validate({"$ref": "#/components/schemas/RegisterRequest"}, fx["register"]["request"])
    validate({"$ref": "#/components/schemas/RegisterPending"}, fx["register"]["pending"])
    for persona in fx["me"].values():
        validate({"$ref": "#/components/schemas/Me"}, persona)
    for schema, value in (("MySettingsRequest", fx["settings"]["request"]), ("ChangePasswordRequest", fx["password"]["request"]),
                          ("DeleteMeRequest", fx["delete"]["request"]), ("MoreRequest", fx["more"]["request"]),
                          ("InviteCreated", fx["invite"]), ("InviteList", fx["invites"]), ("AdminUsers", fx["users"]),
                          ("AccessRequestList", fx["requests"]), ("BankLimitRequest", fx["bankLimit"]["request"]),
                          ("ResetLink", fx["resetLink"]), ("ResetPasswordRequest", fx["reset"]["request"])):
        validate({"$ref": f"#/components/schemas/{schema}"}, value)
    for schema, cases in (("RegisterRequest", fx["register"]["negative"]), ("MySettingsRequest", fx["settings"]["negative"]),
                          ("DeleteMeRequest", fx["delete"]["negative"]), ("MoreRequest", fx["more"]["negative"]),
                          ("BankLimitRequest", fx["bankLimit"]["negative"]), ("ResetPasswordRequest", fx["reset"]["negative"])):
        for case in cases:
            try:
                validate({"$ref": f"#/components/schemas/{schema}"}, case["value"])
            except ValidationError:
                continue
            raise AssertionError(f"{schema} 反例被接受：{case['name']}")
    ax = example("assistant")
    validate({"$ref": "#/components/schemas/AssistantRequest"}, ax["request"])
    validate({"$ref": "#/components/schemas/AssistantReply"}, ax["response"])
    for case in ax["negative"]:
        try:
            validate({"$ref": "#/components/schemas/AssistantRequest"}, case["value"])
        except ValidationError:
            if case["name"] == "最后一条不是本人":
                raise AssertionError("“最后一条不是本人”由服务端拒绝，schema 本身应接受")
            continue
        if case["name"] != "最后一条不是本人":
            raise AssertionError(f"AssistantRequest 反例被接受：{case['name']}")
    sm = example("subscription-mark")
    for case in sm["request"].values():
        validate({"$ref": "#/components/schemas/SubscriptionMarkRequest"}, case)
    validate({"$ref": "#/components/schemas/SubscriptionMarkResult"}, sm["response"])
    for case in sm["negative"]:
        try:
            validate({"$ref": "#/components/schemas/SubscriptionMarkRequest"}, case["value"])
        except ValidationError:
            continue
        raise AssertionError(f"SubscriptionMarkRequest 反例被接受：{case['name']}")
    rj = example("report-job")
    for name in ("plan", "draft", "frozen"):
        validate({"$ref": "#/components/schemas/ReportJob"}, rj[name])
    assert [rj[n]["status"] for n in ("plan", "draft", "frozen")] == ["plan_pending", "draft", "frozen"]
    validate({"$ref": "#/components/schemas/Report"}, rj["report"])
    assert rj["frozen"]["reportId"] == rj["report"]["header"]["id"]


def check_link(call, version):
    """Link 新建、重新授权、撤销及反例。只在专用测试实例上运行。"""
    tokens, results = example("link-token"), example("link-result")
    assert call("post", "/connections/link-token", 201, payload={}, key="lt1") == tokens["create"]["response"]
    upd = call("post", "/connections/link-token", 201, payload={"connectionId": "demo-a"}, key="lt2")
    assert upd["mode"] == "update" and upd["connectionId"] == "demo-a"
    for n, case in enumerate(example("link-errors")["cases"]):
        method, route = case["route"].split(" ")
        kwargs = {"item_id": case["id"]} if "id" in case else {"payload": case["body"], "key": f"neg-{n}"}
        if case.get("scenario"):
            kwargs["scenario"] = case["scenario"]
        if case["name"].startswith("public token 无效"):
            continue  # 需要先用掉 token，放在下面验证
        assert call(method.lower(), route, case["status"], **kwargs)["code"] == case["code"], case["name"]
    created = call("post", "/connections/exchange", 202, payload=results["create"]["request"], key="ex1")
    assert created["connection"] == results["create"]["response"]["connection"]
    assert created["job"]["status"] in ("queued", "running", "updated", "no_changes") and created["job"]["previousVersion"] == version
    assert call("post", "/connections/exchange", 202, payload=results["create"]["request"], key="ex1") == created  # 幂等重放
    used = call("post", "/connections/exchange", 400, payload=results["create"]["request"], key="ex2")  # 一次性 token
    assert used["code"] == "BAD_REQUEST"
    call("get", "/sync-jobs/{id}", 200, item_id=created["job"]["id"])
    repaired = call("post", "/connections/exchange", 202, payload=results["update"]["request"], key="ex3")
    assert repaired["connection"]["id"] == "demo-a" and repaired["job"]["connectionId"] == "demo-a"
    call("delete", "/connections/{id}", 204, item_id=created["connection"]["id"])
    call("delete", "/connections/{id}", 404, item_id=created["connection"]["id"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture-port", type=int, help="本机已启动的合成数据测试服务端口")
    args = parser.parse_args()
    reconcile()
    check_examples()
    if args.fixture_port:
        total = check_http(f"http://127.0.0.1:{args.fixture_port}/api/v1")
    else:
        with create_server(0) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                total = check_http(f"http://127.0.0.1:{server.server_port}/api/v1")
            finally:
                server.shutdown()
                thread.join()
    print(f"通过：账本/日序/分类/分摊/余额对账，近 7 日与本年分类汇总，Link、登录与报告提示正反样例，{total} 个真实本地 HTTP 响应符合契约。")
