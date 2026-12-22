"""网站上的管家对话：本人用一句话说明某笔是什么（“给 X 的 Zelle 是赠予”“Dragon Valley 是餐厅”），
模型通过工具改规则，账本马上重算并发布新版本。

- 模型：OpenAI Responses API（OPENAI_API_KEY / OPENAI_API），用函数调用改规则，不能直接改金额。
- 发给模型的：账本口径说明、当前看板的待核实事项和分类合计、订阅名称、本人这次的对话。不发账户号、机构 ID、令牌。
- 用量：每人每天 AI_DAILY_CHAT 条（默认 40），超出返回 429。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime

import httpx
from sqlalchemy.orm import Session

from . import ai_budget, subscription_marks
from .api.errors import ApiError
from .db.models import MerchantLabel, UserPayee
from .ledger.rules import CATEGORY_LABELS, merchant_key
from .money import fmt_usd

logger = logging.getLogger("finance_api.assistant")
TRANSPORT: httpx.BaseTransport | None = None  # 测试注入
MAX_ROUNDS = 6
BUDGET_SECONDS = 45.0
CATEGORIES = [k for k in CATEGORY_LABELS if k != "confirmed_uncategorized"]
CHANNELS = ["restaurant", "delivery", "treats"]

READ_TOOLS = [
    {"type": "function", "name": "search_transactions", "strict": True,
     "description": "查交易明细：按商户/描述关键词、日期范围、状态筛选，返回日期、商户、金额、账户、怎么算的和原因。回答“哪几笔”“什么时候”“花在哪”之类的问题前先查。",
     "parameters": {"type": "object", "additionalProperties": False,
                    "required": ["text", "from_date", "to_date", "status", "limit"],
                    "properties": {"text": {"type": ["string", "null"], "description": "关键词，例如 Whole Foods；不限就填 null"},
                                   "from_date": {"type": ["string", "null"], "description": "YYYY-MM-DD；null 表示最近 90 天"},
                                   "to_date": {"type": ["string", "null"], "description": "YYYY-MM-DD；null 表示到最新"},
                                   "status": {"type": "string", "enum": ["any", "counted", "review", "pending", "not_counted"],
                                              "description": "counted 计入消费；review 待核实；pending 待入账；not_counted 不算消费的（互转、还款等）"},
                                   "limit": {"type": "integer", "description": "最多返回几笔，1–50"}}}},
    {"type": "function", "name": "month_breakdown", "strict": True,
     "description": "某个月的分类汇总（各类别净额）和金额最大的几笔。",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["month"],
                    "properties": {"month": {"type": "string", "description": "YYYY-MM"}}}},
]

TOOLS = READ_TOOLS + [
    {"type": "function", "name": "set_merchant_category", "strict": True,
     "description": "把某个商户（按银行账单上的商户名）以后的所有交易归到指定类别。本人确认后才调用。",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["merchant", "category", "dining_channel"],
                    "properties": {"merchant": {"type": "string", "description": "账单上的商户名，例如 DRAGON VALLEY EXPRESS"},
                                   "category": {"type": "string", "enum": CATEGORIES},
                                   "dining_channel": {"type": ["string", "null"], "enum": CHANNELS + [None],
                                                      "description": "仅餐饮：restaurant 堂食/到店，delivery 外卖，treats 奶茶咖啡甜品饮料"}}}},
    {"type": "function", "name": "set_payee_category", "strict": True,
     "description": "把转给某个收款人（Zelle、Venmo 等转账，按收款人名字）的钱归到指定类别，例如赠予、房租。本人确认后才调用。",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["payee", "category"],
                    "properties": {"payee": {"type": "string", "description": "收款人名字，和待核实事项里写的一致"},
                                   "category": {"type": "string", "enum": CATEGORIES}}}},
    {"type": "function", "name": "mark_subscription", "strict": True,
     "description": "标记订阅：stopped 已停，active 是订阅（可手动添加），ignore 不是订阅。",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["name", "action", "cadence"],
                    "properties": {"name": {"type": "string", "description": "订阅或商户名"},
                                   "action": {"type": "string", "enum": ["stopped", "active", "ignore"]},
                                   "cadence": {"type": ["string", "null"], "enum": ["monthly", "annual", None]}}}},
]

RULES_TEXT = """你是这个私人记账网站里的管家，用中文和本人对话，称呼本人为“{address}”。语气简洁、专业、亲切，不要说教。

关于这个账本（必须按这些口径回答，不要自己发明）：
- 数据来自 Plaid 连接的银行和信用卡，以及本人推送的购物收据邮件。金额全部由账本程序计算，你不能改金额，也不能编造数字；只能引用下面给出的数字。
- 个人净消费 = 各类别净额（消费减退款）− 别人转给本人的 Zelle 分摊。本人账户之间的互转、信用卡还款、税款、贷款流水不算消费。
- 待入账（pending）交易入账后自动计入，不需要处理。
- 待核实事项是程序判断不了的记录：类别不明的商户、去向不明的转账、找不到原消费的退款等。本人告诉你它是什么后，你用工具改规则，账本会自动重算。
- 类别（id：中文名）：{categories}。餐饮再分 restaurant 餐厅/到店、delivery 外卖、treats 甜品茶饮（含咖啡、奶茶、饮料）。
- 赠予（gifts）是送给别人的钱或礼物，算作本人消费。
- 同一个商户可能有不同用途（例如 7-Eleven 买饮料或加油），这类商户按银行类别归类，有收据时按收据拆分。

怎么做：
- 本人明确说了某个商户或收款人是什么，就直接调用对应工具，然后用一两句话确认改了什么、会影响哪些记录。
- 本人对某条待核实事项表态（“算杂货”“就是餐厅”“没问题”），即使它现在已经按这个类别计入，也要调用 set_merchant_category 记下本人的确认，这条提示才会消失。
  例如熟食区提示：本人说算杂货 → set_merchant_category(商户, groceries)；说是熟食 → set_merchant_category(商户, dining, restaurant)。
- 只有工具返回 ok 才能说“已改好”。没有调用工具、或者没有对应的工具（例如改某一笔的金额、改覆盖范围提示）时，要明确说这次没有改、为什么，不要假装改好。
- 覆盖范围类提示（某家银行的数据只到某天）是事实说明，不能靠规则消除，等银行数据更新后会自动消失。
- 本人说得不清楚（比如没说是哪个商户、类别有歧义）时，先问清楚，不要猜着改。
- 一次可以改多条。改不了的（例如要改某一笔的金额）就如实说明，并建议本人怎么做。
- 像一位真正的管家：回答先给结论和具体数字（日期、金额、账户），需要时顺带提醒值得注意的事（大额支出、即将扣款的订阅、该处理的待核实事项）。
- 回答只用纯文本，不用 Markdown 标题和表格。

你可以用 search_transactions 查任何一笔交易的日期、金额和原因，用 month_breakdown 查任意月份的分类。
本人问到具体某几笔、某个商户、某段时间时，先查再答，不要说“看板没有列出”。

今天（美西时间）：{today}。看板版本 {version}，数据截至 {cutoff}。
同步情况：
{sync}
账户余额（资产为正、欠款为负）：
{accounts}
净资产 {net_worth} = 资产 {assets} − 欠款 {liabilities}{pending_math}
本月 {month_period}：个人净消费 {month_net}；分类：{categories_now}
近七日个人净消费 {week_net}；本年分类：{categories_year}
订阅：
{subscriptions}
待入账（{pending_count} 笔，入账后自动计入）：{pending}
待核实事项（{issue_count} 条）：
{issues}"""


def _cats(cats: list) -> str:
    return "；".join(f"{c.get('label') or c.get('id')} {_usd(c.get('netCents'))}" for c in cats[:14]) or "无"


def build_instructions(dashboard: dict | None, subscriptions: dict | None, address: str, today: str = "") -> str:
    d = dashboard or {}
    month, week = d.get("month") or {}, d.get("week") or {}
    period = month.get("period") or {}
    cats = (d.get("spending") or {}).get("categories") or []
    year = ((d.get("categoryPeriods") or {}).get("year") or {}).get("categories") or []
    issues = [i for i in d.get("issues") or [] if i.get("kind") != "pending"]
    pending = [i for i in d.get("issues") or [] if i.get("kind") == "pending"]
    subs = subscriptions or {}
    sub_lines = [f"  - {s['name']}（{'月付' if g == 'monthly' else '年付'}）{_usd(s.get('amountCents'))}，上次扣款 "
                 f"{s.get('lastPostedOn') or '未知'}，下次 {s.get('nextDueOn') or '未知'}"
                 for g in ("monthly", "annual") for s in subs.get(g, [])]
    sub_lines += [f"  - {c['name']}：已停（最后扣款 {c.get('lastPostedOn') or c.get('endsOn') or '未知'}）"
                  for c in subs.get("cancelled", [])[:15]]
    conns = d.get("connections") or []
    sync = "\n".join(f"  - {c.get('institution')}：状态 {c.get('status')}，App 上次读取 {c.get('appLastSuccessfulReadAt') or '未知'}，"
                     f"银行交易更新 {c.get('transactionSourceUpdatedAt') or '未知'}，流水覆盖 "
                     f"{(c.get('coverage') or {}).get('from', '?')} 至 {(c.get('coverage') or {}).get('through', '?')}"
                     for c in conns) or "  无已连接银行"
    accounts = "\n".join(f"  - {a.get('label')}：{_usd(a.get('positionCents'))}"
                         + (f"（额度 {_usd(a['creditLimitCents'])}）" if a.get("creditLimitCents") else "")
                         for c in conns for a in c.get("accounts", [])) or "  无"
    pend = []
    if d.get("pendingCardChargesCents"):
        pend.append(f" − 信用卡待入账 {_usd(d['pendingCardChargesCents'])}")
    if d.get("pendingCashChargesCents"):
        pend.append(f" − 支票/储蓄待入账 {_usd(d['pendingCashChargesCents'])}")
    return RULES_TEXT.format(
        today=today or "未知", sync=sync, accounts=accounts,
        net_worth=_usd(d.get("netWorthCents")), assets=_usd(d.get("assetsCents")),
        liabilities=_usd(d.get("liabilitiesCents")), pending_math="".join(pend),
        categories_year=_cats(year),
        pending_count=len(pending),
        pending="；".join(f"{i.get('text', '').replace('，尚无已入账记录。', '')} {_usd(i.get('amountCents'))}"
                         for i in pending[:15]) or "无",
        address=address or "先生",
        categories="、".join(f"{k}：{v}" for k, v in CATEGORY_LABELS.items() if k != "confirmed_uncategorized"),
        version=d.get("version", "无"), cutoff=d.get("cutoff", "未知"),
        month_period=f"{period.get('from', '?')} 至 {period.get('through', '?')}",
        month_net=_usd(month.get("personalNetCents")), week_net=_usd(week.get("personalNetCents")),
        categories_now=_cats(cats),
        subscriptions="\n".join(sub_lines[:40]) or "  无",
        issue_count=len(issues),
        issues="\n".join(f"  {n + 1}. [{i.get('kind')}] {i.get('text')}" for n, i in enumerate(issues[:40])) or "  无",
    )


def _usd(cents) -> str:
    return "未知" if cents is None else fmt_usd(cents)


def validate(payload) -> list[dict]:
    messages = payload.get("messages") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or set(payload) - {"messages"} or not isinstance(messages, list) \
            or not 1 <= len(messages) <= 20:
        raise ApiError(400, "BAD_REQUEST", "需要 messages（1–20 条）。")
    out = []
    for m in messages:
        if not isinstance(m, dict) or set(m) != {"role", "content"} or m["role"] not in ("user", "assistant") \
                or not isinstance(m["content"], str) or not 1 <= len(m["content"]) <= 2000:
            raise ApiError(400, "BAD_REQUEST", "每条消息需要 role（user/assistant）和 1–2000 字的 content。")
        out.append({"role": m["role"], "content": m["content"]})
    if out[-1]["role"] != "user":
        raise ApiError(400, "BAD_REQUEST", "最后一条消息需要是本人说的话。")
    return out


KIND_TEXT = {"spend": "计入消费", "refund": "退款冲减", "split": "Zelle 分摊抵扣", "review": "待核实（暂不计入）",
             "pending": "待入账（暂不计入）", "ignored": "不算消费", "excluded": "排除在日常支出外", "superseded": "已被入账记录取代"}
STATUS_KINDS = {"counted": {"spend", "refund", "split"}, "review": {"review"}, "pending": {"pending"},
                "not_counted": {"ignored", "excluded", "superseded"}}


class LedgerLookup:
    """管家查明细时才重算一次账本（和看板同一套规则）；没有银行连接时退回看板里的本月逐笔明细。"""

    def __init__(self, db: Session, user_id: str, settings, now: datetime, dashboard: dict | None):
        self.db, self.user_id, self.settings, self.now, self.dashboard = db, user_id, settings, now, dashboard or {}
        self._view = False

    def view(self):
        if self._view is False:
            self._view = None
            try:
                from .ai_labels import rules_for_user
                from .ledger.engine import build_dashboard
                from .ledger.model import snapshot_from_dict
                from .plaid_service import build_connected_raw
                raw = build_connected_raw(self.db, self.user_id, self.settings, self.now)
                if raw and raw.get("transactions"):
                    _, self._view = build_dashboard(snapshot_from_dict({**raw, "version": "assistant"}),
                                                    rules_for_user(self.db, self.user_id, self.settings))
            except Exception:
                logger.exception("管家查账：重算失败，改用看板明细")
        return self._view

    def search(self, args: dict) -> dict:
        from datetime import date, timedelta
        text = " ".join(str(args.get("text") or "").lower().split())
        try:
            start = date.fromisoformat(args["from_date"]) if args.get("from_date") else None
            end = date.fromisoformat(args["to_date"]) if args.get("to_date") else None
        except ValueError:
            return {"ok": False, "error": "日期格式应为 YYYY-MM-DD"}
        limit = max(1, min(50, int(args.get("limit") or 20)))
        kinds = STATUS_KINDS.get(args.get("status") or "any")
        view = self.view()
        if view is None:
            items = [{"date": day["date"], "merchant": i["merchant"], "amount": _usd(i["amountCents"]),
                      "category": CATEGORY_LABELS.get(i["categoryId"], i["categoryId"]), "how": "计入消费",
                      "reason": i.get("reason")}
                     for day in (self.dashboard.get("spending") or {}).get("dayItems") or [] for i in day["items"]
                     if not text or text in i["merchant"].lower()]
            return {"ok": True, "source": "看板本月明细", "count": len(items), "transactions": items[-limit:]}
        start = start or (view.snapshot.cutoff - timedelta(days=90))
        accounts = view.snapshot.accounts
        txs = {t.id: t for t in view.snapshot.transactions}
        rows = []
        for d in view.decisions:
            t = txs.get(d.tx_id)
            on = d.posted_on or (t.posted_on if t else None)
            if t is None or on is None or on < start or (end and on > end) or (kinds and d.kind not in kinds):
                continue
            hay = " ".join(x for x in (t.merchant, t.counterparty, t.description) if x).lower()
            if text and text not in hay:
                continue
            rows.append((on, {
                "date": on.isoformat(), "merchant": t.merchant or t.counterparty or _clean_desc(t.description),
                "description": _clean_desc(t.description), "amount": _usd(t.amount_cents),
                "account": accounts[t.account_id].label if t.account_id in accounts else None,
                "how": KIND_TEXT.get(d.kind, d.kind),
                "category": CATEGORY_LABELS.get(d.category, d.category) if d.category else None,
                "breakdown": d.breakdown, "reason": d.reason,
                "issue": d.issue.text if d.issue is not None else None}))
        rows.sort(key=lambda r: r[0], reverse=True)
        return {"ok": True, "count": len(rows), "transactions": [r for _, r in rows[:limit]]}

    def month(self, month: str) -> dict:
        import re as _re
        if not _re.fullmatch(r"\d{4}-\d{2}", month or ""):
            return {"ok": False, "error": "月份格式应为 YYYY-MM"}
        view = self.view()
        if view is None:
            return {"ok": False, "error": "没有银行连接，只能看本月看板"}
        from .ledger.engine import month_categories
        data = month_categories(view, month)
        items = sorted((i for day in data["dayItems"] for i in day["items"]), key=lambda i: -i["amountCents"])[:15]
        return {"ok": True, "month": month, "coverage": data["coverage"],
                "categories": [{"category": c.get("label") or c.get("id"), "net": _usd(c.get("netCents"))}
                               for c in data["categories"]],
                "largest": [{"merchant": i["merchant"], "amount": _usd(i["amountCents"]),
                             "category": CATEGORY_LABELS.get(i["categoryId"], i["categoryId"])} for i in items]}


def _clean_desc(text: str | None) -> str | None:
    """去掉描述里含数字的词（参考号、卡号片段、门店号）。"""
    if not text:
        return None
    return " ".join(w for w in text.split() if not any(c.isdigit() for c in w))[:80] or None


def run_tool(db: Session, user_id: str, name: str, args: dict, now: datetime,
             lookup: "LedgerLookup | None" = None) -> tuple[dict, dict | None]:
    """执行一次工具调用，返回 (给模型的结果, 给页面的动作说明或 None)。"""
    try:
        if name == "search_transactions" and lookup is not None:
            return lookup.search(args), None
        if name == "month_breakdown" and lookup is not None:
            return lookup.month(args.get("month")), None
        if name == "set_merchant_category":
            key = merchant_key(args.get("merchant"))
            category = args.get("category")
            if not key or category not in CATEGORIES:
                return {"ok": False, "error": "商户名或类别无效"}, None
            channel = args.get("dining_channel") if category == "dining" and args.get("dining_channel") in CHANNELS else None
            row = db.get(MerchantLabel, (user_id, key)) or MerchantLabel(user_id=user_id, merchant_key=key)
            row.category, row.dining_channel, row.confidence = category, channel, 1.0
            row.source, row.model, row.evidence, row.updated_at = "user", None, "本人在对话里确认", now
            db.add(row)
            label = CATEGORY_LABELS[category] + ({"restaurant": "·餐厅", "delivery": "·外卖", "treats": "·甜品茶饮"}.get(channel or "", ""))
            return {"ok": True, "merchant_key": key}, {"kind": "merchant_category", "summary": f"{args.get('merchant')} → {label}"}
        if name == "set_payee_category":
            payee = " ".join(str(args.get("payee") or "").split())[:80]
            category = args.get("category")
            if not payee or category not in CATEGORIES:
                return {"ok": False, "error": "收款人或类别无效"}, None
            row = db.get(UserPayee, (user_id, payee)) or UserPayee(user_id=user_id, name=payee)
            row.category, row.updated_at = category, now
            db.add(row)
            return {"ok": True}, {"kind": "payee_category", "summary": f"转给 {payee} 的钱 → {CATEGORY_LABELS[category]}"}
        if name == "mark_subscription":
            payload = {"action": args.get("action"), "name": args.get("name")}
            if args.get("cadence"):
                payload["cadence"] = args["cadence"]
            mark = subscription_marks.save_mark(db, user_id, payload, now)
            word = {"stopped": "已停", "active": "是订阅", "ignore": "不是订阅"}[mark["action"]]
            return {"ok": True}, {"kind": "subscription_mark", "summary": f"订阅 {args.get('name')} → {word}"}
    except ApiError as error:
        return {"ok": False, "error": str(error)}, None
    return {"ok": False, "error": "没有这个工具"}, None


def _text(data: dict) -> str:
    return "".join(part.get("text", "") for item in data.get("output", []) if item.get("type") == "message"
                   for part in item.get("content", []) if part.get("type") == "output_text").strip()


def chat(db: Session, user_id: str, settings, messages: list[dict], dashboard: dict | None,
         subscriptions: dict | None, now: datetime) -> dict:
    if not settings.openai_api_key:
        raise ApiError(503, "AI_UNAVAILABLE", "还没有配置模型，暂时不能对话。")
    from .accounts import ai_allowed
    if not ai_allowed(db, user_id, settings):
        raise ApiError(503, "AI_UNAVAILABLE", "AI 已关闭，可在“账号与隐私”里打开。")
    if ai_budget.remaining(db, user_id, settings, "chat", now) <= 0:
        raise ApiError(429, "RATE_LIMITED", "今天的对话额度已用完，明天再来。")
    ai_budget.record(db, user_id, "chat", 1, now)
    address = settings.for_user(user_id).report_address if hasattr(settings, "for_user") else "先生"
    from .timeutil import PT
    instructions = build_instructions(dashboard, subscriptions, address, now.astimezone(PT).date().isoformat())
    lookup = LedgerLookup(db, user_id, settings, now, dashboard)
    conversation: list = [dict(m) for m in messages]
    actions: list[dict] = []
    started = time.monotonic()
    reply = ""
    rounds = 0
    with httpx.Client(transport=TRANSPORT) as client:
        for _ in range(MAX_ROUNDS):
            rounds += 1
            left = BUDGET_SECONDS - (time.monotonic() - started)
            if left < 5:
                break
            body = {"model": settings.openai_model, "instructions": instructions, "input": conversation,
                    "tools": TOOLS, "store": False, "include": ["reasoning.encrypted_content"],
                    "max_output_tokens": 3000}
            if settings.openai_reasoning_effort:
                body["reasoning"] = {"effort": settings.openai_reasoning_effort}
            try:
                r = client.post(f"{settings.openai_base_url}/responses", json=body, timeout=left,
                                headers={"Authorization": f"Bearer {settings.openai_api_key}"})
            except httpx.HTTPError as exc:
                logger.warning("对话调用失败：%s", type(exc).__name__)
                raise ApiError(503, "AI_UNAVAILABLE", "模型暂时连不上，请稍后再试。") from exc
            if r.status_code != 200:
                logger.warning("对话调用失败：HTTP %s", r.status_code)
                raise ApiError(503, "AI_UNAVAILABLE", "模型暂时不可用，请稍后再试。")
            data = r.json()
            calls = [o for o in data.get("output", []) if o.get("type") == "function_call"]
            if not calls:
                reply = _text(data)
                break
            conversation += data.get("output", [])
            for call in calls:
                try:
                    args = json.loads(call.get("arguments") or "{}")
                except ValueError:
                    args = {}
                result, action = run_tool(db, user_id, call.get("name"), args, now, lookup)
                if action:
                    actions.append(action)
                conversation.append({"type": "function_call_output", "call_id": call.get("call_id"),
                                     "output": json.dumps(result, ensure_ascii=False, default=str)[:20000]})
    db.flush()
    if not reply:
        reply = ("已按您说的改好：" + "；".join(a["summary"] for a in actions) + "。") if actions else \
            "这次没能得出回答，请换个说法再试一次。"
    logger.info("对话：调用模型 %d 次，改了 %d 条规则，用时 %.1f 秒", rounds, len(actions), time.monotonic() - started)
    return {"reply": reply[:4000], "actions": actions}
