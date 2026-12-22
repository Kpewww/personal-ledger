"""运行配置，全部来自环境变量（字段说明见 .env.example）。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]  # apps/api
DEMO_SNAPSHOT = APP_ROOT / "fixtures" / "demo" / "snapshot.json"
DEMO_USER_ID = "demo-user"


def neon_model_id(model: str) -> str:
    """Neon AI Gateway 的模型目录 ID 不带提供方前缀，版本号里的点写成横线（gpt-6.2-sol → gpt-6-2-sol）。"""
    return model.rsplit("/", 1)[-1].replace(".", "-")


def _openai_endpoint() -> dict:
    """OpenAI Responses API 的地址、密钥和模型。

    配了 NEON_AI_GATEWAY_TOKEN 和 NEON_AI_GATEWAY_BASE_URL 时改走 Neon AI Gateway：
    同样的 Responses API（分支网关地址 + /openai/v1），费用从 Neon 的 AI 预付额度里扣；
    模型用 NEON_AI_GATEWAY_MODEL，不设就把 OPENAI_MODEL 换成 Neon 的目录写法。
    删掉这两个变量就回到直连 OpenAI（OPENAI_API）。
    """
    model = os.environ.get("OPENAI_MODEL") or "gpt-6.2-sol"
    token = os.environ.get("NEON_AI_GATEWAY_TOKEN") or None
    base = (os.environ.get("NEON_AI_GATEWAY_BASE_URL") or "").strip().rstrip("/")
    if token and base:
        if not base.startswith("https://"):
            base = "https://" + base.removeprefix("http://")
        return {"openai_api_key": token,
                "openai_model": os.environ.get("NEON_AI_GATEWAY_MODEL") or neon_model_id(model),
                "openai_base_url": f"{base}/openai/v1"}
    # Vercel 里变量名是 OPENAI_API；OPENAI_API_KEY 是常见写法，两个都认
    return {"openai_api_key": os.environ.get("OPENAI_API_KEY") or os.environ.get("OPENAI_API") or None,
            "openai_model": model,
            "openai_base_url": (os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")}


def normalize_database_url(url: str) -> str:
    """托管平台常给 postgres:// 或 postgresql://；本项目用 psycopg 3 驱动。"""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    return default if raw is None else raw.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    try:
        return max(0, int(raw)) if raw else default
    except ValueError:
        return default


def parse_login_accounts(raw: str | None) -> tuple[tuple[str, str, str], ...]:
    """`用户名:密码:user_id;…`。密码里可以有冒号（取第一个和最后一个冒号切分）。只在内存里使用，不写库不进日志。"""
    out = []
    for item in (raw or "").split(";"):
        item = item.strip()
        if item.count(":") < 2:
            continue
        username, rest = item.split(":", 1)
        password, user_id = rest.rsplit(":", 1)
        if username.strip() and password and user_id.strip():
            out.append((username.strip().lower(), password, user_id.strip()))
    return tuple(out)


# 可以按用户覆盖的配置：环境变量写成 `<名字>__<USER_ID 大写>`，例如 REPORT_ADDRESS__PARTNER
USER_OVERRIDABLE = {
    "LEDGER_FIXED_PAYEES": "ledger_fixed_payees",
    "LEDGER_FIXED_PAYEES_EXTRA": "ledger_fixed_payees",
    "LEDGER_MERCHANT_RULES": "ledger_merchant_rules",
    "LEDGER_MERCHANT_RULES_EXTRA": "ledger_merchant_rules",
    "LEDGER_SELF_NAMES": "self_names",
    "LEDGER_CARD_NICKNAMES": "ledger_card_nicknames",
    "REPORT_ADDRESS": "report_address",
    "REPORT_EMAIL": "owner_email",
}


def _user_overrides() -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for key, value in os.environ.items():
        name, sep, uid = key.partition("__")
        if sep and name in USER_OVERRIDABLE and uid:
            out.setdefault(uid.lower(), {})[name] = value
    return out


@dataclass(frozen=True)
class Settings:
    app_env: str = "development"  # development | test | production
    database_url: str = f"sqlite:///{APP_ROOT / 'var' / 'finance.sqlite'}"
    demo_mode: bool = False
    owner_user_id: str | None = None
    session_ttl_hours: int = 24 * 14
    cookie_secure: bool = True
    self_names: frozenset[str] = field(default_factory=frozenset)
    ledger_fixed_payees: str | None = None  # “收款人=类别;…”，真实姓名只放在运行环境
    ledger_merchant_rules: str | None = None  # “关键词=类别[:餐饮渠道][@<金额];…”
    ledger_card_nicknames: str | None = None  # “尾号=简称;…”，例如 1234=CSP；尾号只放在运行环境
    ledger_deli_hints: str | None = None  # 有熟食区的超市名单（逗号分隔），不设用代码默认
    ledger_deli_hint_max_cents: int | None = None  # 熟食区提示的金额上限（美分），默认 $25
    version_retention: int = 20
    sync_jobs_per_hour: int = 6
    plaid_env: str = "sandbox"
    plaid_client_id: str | None = None
    plaid_secret: str | None = None
    plaid_webhook_url: str | None = None
    plaid_redirect_uri: str | None = None  # OAuth 机构返回地址；须与 Plaid 后台登记一致
    plaid_days_requested: int = 730
    plaid_max_items_per_member: int = 3  # 邀请来的朋友（member）最多连几家银行；本人和 LOGIN_ACCOUNTS 里的账号不限
    invite_ttl_days: int = 3  # 邀请链接有效天数
    plaid_item_budget: int = 20  # 所有人加起来最多连几家银行（Plaid 免费试用 20 个）；朋友受限，本人和配置里的账号 不受限
    max_members: int = 4  # 最多几位朋友（member，不含本人和 LOGIN_ACCOUNTS）；满了以后注册会变成发给管理员的申请
    plaid_refresh_enabled: bool = False  # /transactions/refresh 需向 Plaid 申请开通
    plaid_refresh_daily_limit: int = 5  # 每个连接每天最多“向银行请求更新”几次（按次计费）
    plaid_trust_datetime: bool = False
    token_encryption_key: str | None = None
    owner_email: str | None = None  # 唯一允许登录的邮箱
    app_base_url: str | None = None  # 登录链接指向的前端站点，例如 https://xxx.vercel.app
    resend_api_key: str | None = None
    mail_from: str = "个人账本 <onboarding@resend.dev>"
    serverless: bool = False  # Vercel 等无服务器运行：作业在请求内执行，不依赖后台线程
    migrate_on_start: bool = False
    cron_secret: str | None = None  # Vercel Cron 以 Authorization: Bearer <CRON_SECRET> 调用定时端点
    # 可选：报告措辞模型（OpenAI 兼容接口，例如 DeepSeek）。三项都配置才启用，否则用规则稿。
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_send_merchants: bool = True  # 是否把商户名发给模型（账户、机构、账号、交易 ID 一律不发）
    llm_reasoning_effort: str | None = None  # 思考模型的 reasoning_effort（DeepSeek：low/high/max）；不设则不发送
    report_address: str = "先生"  # 简报里管家对本人的称呼
    # 定时任务到期后直接生成草稿并把简报发到本人邮箱（不用登录网站放行）；验收冻结仍可在网站上做
    report_auto_generate: bool = False
    # 首选措辞模型：OpenAI（Responses API）。配置了就先用它，失败或稿子不合格再用上面的 LLM_*（DeepSeek）。
    openai_api_key: str | None = None
    openai_model: str = "gpt-6.2-sol"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_reasoning_effort: str | None = "low"
    # 规则识别不出的商户交给 OpenAI 联网判断（需要 OPENAI_API_KEY / OPENAI_API）
    ai_classify_enabled: bool = True
    ai_classify_min_confidence: float = 0.7  # 达到才直接归入，否则列进待核实请本人决定
    ai_classify_batch: int = 12  # 每次同步最多问多少个商户
    ai_classify_seconds: float = 30.0  # 同步作业开始后这么久之内才发起识别（无服务器函数上限 60 秒）
    # OpenAI 每人每天（PT）的用量上限，见 ai_budget.py；设为 0 表示这项不用 OpenAI
    ai_share_labels: bool = False  # 是否让一位用户借用另一位用户联网识别出的商户类别（默认关：各算各的）
    ai_daily_classify: int = 40  # 联网识别的商户数
    ai_daily_receipt: int = 30  # 解析的订单邮件封数
    ai_daily_report: int = 4  # OpenAI 撰写简报的次数（超过改用 DeepSeek 或规则稿）
    ai_daily_chat: int = 40  # 网站对话（管家助手）的消息数
    llm_budget_seconds: float = 50.0  # 放行后从开始同步算起，留给所有模型调用的总时间（Vercel 函数上限 60 秒）
    # 用户名密码登录：((用户名, 密码, user_id), …)，来自敏感环境变量 LOGIN_ACCOUNTS
    login_accounts: tuple = ()
    # 订单邮件推送令牌：((令牌, user_id), …)，来自敏感环境变量 EVIDENCE_TOKENS（令牌:user_id;…）
    evidence_tokens: tuple = ()
    public_api_url: str | None = None  # 后端对外地址，用于生成收据脚本里的推送地址
    user_overrides: dict = field(default_factory=dict)  # user_id（小写）→ {变量名: 值}
    inherit_default_payees: bool = True  # 代码里的默认固定收款人只给本人用

    @property
    def allowed_user_ids(self) -> frozenset[str]:
        ids = {uid for _, _, uid in self.login_accounts}
        if self.owner_user_id:
            ids.add(self.owner_user_id)
        return frozenset(ids)

    def is_primary(self, user_id: str) -> bool:
        return self.owner_user_id is None or user_id == self.owner_user_id

    def for_user(self, user_id: str) -> "Settings":
        """返回这个用户自己的配置：本人原样；其他账号用 `<名字>__<USER_ID>` 覆盖，且不继承本人的默认值。"""
        if self.is_primary(user_id):
            return self
        from dataclasses import replace
        raw = self.user_overrides.get(user_id.lower(), {})
        return replace(
            self,
            ledger_fixed_payees=";".join(x for x in (raw.get("LEDGER_FIXED_PAYEES"),
                                                     raw.get("LEDGER_FIXED_PAYEES_EXTRA")) if x) or None,
            ledger_merchant_rules=";".join(x for x in (raw.get("LEDGER_MERCHANT_RULES"),
                                                       raw.get("LEDGER_MERCHANT_RULES_EXTRA")) if x) or None,
            self_names=frozenset(n.strip() for n in raw.get("LEDGER_SELF_NAMES", "").split(",") if n.strip()),
            ledger_card_nicknames=raw.get("LEDGER_CARD_NICKNAMES"),
            report_address=(raw.get("REPORT_ADDRESS") or "您").strip(),
            owner_email=(raw.get("REPORT_EMAIL") or "").strip().lower() or None,
            inherit_default_payees=False,
        )

    def __post_init__(self):
        if self.app_env == "production" and self.plaid_env == "sandbox" and self.plaid_client_id:
            raise RuntimeError("生产环境不能使用 Plaid Sandbox。")
        if self.app_env == "production" and self.demo_mode:
            raise RuntimeError("生产环境不能开启 DEMO_MODE（演示身份与 X-Demo-Scenario 仅用于测试实例）。")

    @classmethod
    def from_env(cls, **overrides) -> "Settings":
        values = dict(
            app_env=os.environ.get("APP_ENV", "development"),
            database_url=normalize_database_url(os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL") or cls.database_url),
            demo_mode=_bool("DEMO_MODE", False),
            owner_user_id=os.environ.get("OWNER_USER_ID") or None,
            session_ttl_hours=int(os.environ.get("SESSION_TTL_HOURS", 24 * 14)),
            cookie_secure=_bool("COOKIE_SECURE", True),
            self_names=frozenset(n.strip() for n in os.environ.get("LEDGER_SELF_NAMES", "").split(",") if n.strip()),
            # LEDGER_FIXED_PAYEES 是 Sensitive（读不回来），追加的收款人写在 LEDGER_FIXED_PAYEES_EXTRA，两者合并
            ledger_fixed_payees=";".join(x for x in (os.environ.get("LEDGER_FIXED_PAYEES"),
                                                     os.environ.get("LEDGER_FIXED_PAYEES_EXTRA")) if x) or None,
            # LEDGER_MERCHANT_RULES 是 Sensitive（读不回来），追加规则写在 LEDGER_MERCHANT_RULES_EXTRA，两者合并
            ledger_merchant_rules=";".join(x for x in (os.environ.get("LEDGER_MERCHANT_RULES"),
                                                       os.environ.get("LEDGER_MERCHANT_RULES_EXTRA")) if x) or None,
            ledger_deli_hints=os.environ.get("LEDGER_DELI_HINTS") or None,
            ledger_card_nicknames=os.environ.get("LEDGER_CARD_NICKNAMES") or None,
            ledger_deli_hint_max_cents=int(round(float(os.environ["LEDGER_DELI_HINT_MAX"]) * 100))
            if os.environ.get("LEDGER_DELI_HINT_MAX") else None,
            plaid_refresh_daily_limit=int(os.environ.get("PLAID_REFRESH_DAILY_LIMIT", 5)),
            version_retention=int(os.environ.get("VERSION_RETENTION", 20)),
            sync_jobs_per_hour=int(os.environ.get("SYNC_JOBS_PER_HOUR", 6)),
            plaid_env=os.environ.get("PLAID_ENV", "sandbox"),
            plaid_client_id=os.environ.get("PLAID_CLIENT_ID") or None,
            plaid_secret=os.environ.get("PLAID_SECRET") or None,
            plaid_webhook_url=os.environ.get("PLAID_WEBHOOK_URL") or None,
            plaid_redirect_uri=os.environ.get("PLAID_REDIRECT_URI") or None,
            plaid_days_requested=int(os.environ.get("PLAID_DAYS_REQUESTED", 730)),
            plaid_refresh_enabled=_bool("PLAID_REFRESH_ENABLED", False),
            plaid_trust_datetime=_bool("PLAID_TRUST_DATETIME", False),
            token_encryption_key=os.environ.get("TOKEN_ENCRYPTION_KEY") or None,
            owner_email=(os.environ.get("OWNER_EMAIL") or "").strip().lower() or None,
            app_base_url=(os.environ.get("APP_BASE_URL") or "").rstrip("/") or None,
            plaid_max_items_per_member=_int("PLAID_MAX_ITEMS_PER_MEMBER", 3),
            invite_ttl_days=_int("INVITE_TTL_DAYS", 3) or 3,
            plaid_item_budget=_int("PLAID_ITEM_BUDGET", 20),
            max_members=_int("MAX_MEMBERS", 4),
            resend_api_key=os.environ.get("RESEND_API_KEY") or None,
            mail_from=os.environ.get("MAIL_FROM") or "个人账本 <onboarding@resend.dev>",
            serverless=_bool("SERVERLESS", bool(os.environ.get("VERCEL"))),
            migrate_on_start=_bool("MIGRATE_ON_START", False),
            cron_secret=os.environ.get("CRON_SECRET") or None,
            # 通用写法 LLM_*；只配置 DEEPSEEK_API_KEY 时默认用 DeepSeek 的 OpenAI 兼容接口（deepseek-v4-pro，思考强度 low）
            llm_base_url=(os.environ.get("LLM_BASE_URL") or ("https://api.deepseek.com" if os.environ.get("DEEPSEEK_API_KEY") else "")).rstrip("/") or None,
            llm_api_key=os.environ.get("LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or None,
            llm_model=os.environ.get("LLM_MODEL") or ("deepseek-v4-pro" if os.environ.get("DEEPSEEK_API_KEY") else None),
            llm_send_merchants=_bool("LLM_SEND_MERCHANTS", True),
            llm_reasoning_effort=os.environ.get("LLM_REASONING_EFFORT")
            or ("low" if os.environ.get("DEEPSEEK_API_KEY") and not os.environ.get("LLM_BASE_URL") else None),
            report_address=(os.environ.get("REPORT_ADDRESS") or "先生").strip(),
            report_auto_generate=_bool("REPORT_AUTO_GENERATE", False),
            login_accounts=parse_login_accounts(os.environ.get("LOGIN_ACCOUNTS")),
            public_api_url=(os.environ.get("PUBLIC_API_URL") or "").rstrip("/") or None,
            evidence_tokens=tuple((t.strip(), u.strip()) for t, _, u in
                                  (x.rpartition(":") for x in (os.environ.get("EVIDENCE_TOKENS") or "").split(";"))
                                  if len(t.strip()) >= 24 and u.strip()),
            user_overrides=_user_overrides(),
            # 配了 NEON_AI_GATEWAY_* 就经 Neon AI Gateway 调用（用 Neon 的 AI 预付额度），见 _openai_endpoint
            **_openai_endpoint(),
            openai_reasoning_effort=os.environ.get("OPENAI_REASONING_EFFORT", "low") or None,
            llm_budget_seconds=float(os.environ.get("LLM_BUDGET_SECONDS") or 50),
            ai_classify_enabled=_bool("AI_CLASSIFY_ENABLED", True),
            ai_classify_min_confidence=float(os.environ.get("AI_CLASSIFY_MIN_CONFIDENCE") or 0.7),
            ai_classify_batch=int(os.environ.get("AI_CLASSIFY_BATCH") or 12),
            ai_classify_seconds=float(os.environ.get("AI_CLASSIFY_SECONDS") or 30),
            ai_share_labels=_bool("AI_SHARE_LABELS", False),
            ai_daily_classify=_int("AI_DAILY_CLASSIFY", 40),
            ai_daily_receipt=_int("AI_DAILY_RECEIPT", 30),
            ai_daily_report=_int("AI_DAILY_REPORT", 4),
            ai_daily_chat=_int("AI_DAILY_CHAT", 40),
        )
        values.update(overrides)
        return cls(**values)
