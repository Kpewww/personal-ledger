"""requirements.md §3 的记账口径，以数据表达，便于逐条测试和版本化。"""
import re
from datetime import date
from dataclasses import dataclass, field

RULES_VERSION = "1.2.3"  # 1.2.3：看板新增最近 90 天逐日个人净消费 recentDays；1.2.2：看板新增本月收入 incomeDays；1.2.1：待入账计入转给固定收款人的 Zelle。改版本号后，读取看板时会按新逻辑重算一次已发布的看板

CATEGORY_LABELS = {
    "groceries": "杂货",
    "dining": "餐饮",
    "shopping": "购物",
    "subscriptions": "订阅",
    "rent": "房租",
    "utilities": "水电网络",
    "phone": "话费",
    "transport": "交通",
    "health": "医疗",
    "travel": "旅行",
    "entertainment": "娱乐",
    "fitness": "健身",
    "personal_care": "个人护理",
    "fees": "银行费用",
    "gifts": "赠予",
    "other": "其他",
    "confirmed_uncategorized": "已确认消费·类别待核实",
}


def _words(text: str | None) -> list[str]:
    return re.findall(r"[0-9a-z\u4e00-\u9fff&']+", (text or "").lower())


@dataclass(frozen=True)
class MerchantRule:
    """本人确认过的商户规则：商户名或描述含关键词时，归到指定类别（可带餐饮渠道、金额上限）。"""
    keyword: str
    category: str
    dining_channel: str | None = None
    max_cents: int | None = None  # 只对不超过该金额的交易生效（例如超市熟食区的小额消费）
    source: str = "user"  # user：本人写的规则；directory：代码内置的常见商户名单（整词匹配）

    def matches(self, text: str, amount_cents: int) -> bool:
        if self.max_cents is not None and amount_cents > self.max_cents:
            return False
        key = " ".join(_words(self.keyword))
        if not key:
            return False
        if self.source == "directory":
            return f" {key} " in f" {' '.join(_words(text))} "
        return key in " ".join(_words(text))


def parse_merchant_rules(raw: str | None, source: str = "user") -> tuple[MerchantRule, ...]:
    """格式：`关键词=类别[:餐饮渠道][@<金额]`，用分号分隔，例如 `SOME GYM=fitness;SOME MART=dining:restaurant@<20`。"""
    rules = []
    for item in (raw or "").split(";"):
        if "=" not in item:
            continue
        keyword, target = (x.strip() for x in item.split("=", 1))
        limit = None
        if "@<" in target:
            target, amount = target.split("@<", 1)
            limit = int(round(float(amount) * 100))
        category, _, channel = target.partition(":")
        if keyword and category:
            rules.append(MerchantRule(keyword, category.strip(), channel.strip() or None, limit, source))
    return tuple(rules)


def parse_payees(raw: str | None) -> dict[str, str]:
    """格式：`收款人=类别`，用分号分隔。真实姓名只放在运行环境变量里，不进代码仓库。"""
    out = {}
    for item in (raw or "").split(";"):
        if "=" in item:
            name, category = (x.strip() for x in item.split("=", 1))
            if name and category:
                out[name] = category
    return out


@dataclass(frozen=True)
class Rules:
    version: str = RULES_VERSION
    # 固定转出：收款人 → 类别。按词匹配、不分大小写：别名是收款人开头的完整词（“Ann” 匹配 “ANN LEE”），
    # 或银行截断后的收款人是别名开头（“ANN” 匹配 “Ann Lee”）。只对转出方向生效。
    # 真实收款人只放在运行环境（LEDGER_FIXED_PAYEES），代码里不写任何人的名字
    fixed_payees: dict[str, str] = field(default_factory=dict)
    merchant_rules: tuple[MerchantRule, ...] = ()
    # 多用途商户（同名可能是饮料、加油或日用品）：不送模型识别，明细里标明
    multi_use_merchants: tuple[str, ...] = ()
    # 本人名下账户在 Zelle/转账中可能出现的名字（互转排除）。真实值放在运行环境配置。
    self_names: frozenset[str] = frozenset()
    transfer_channels: frozenset[str] = frozenset({"zelle", "ach", "transfer", "check"})
    ignored_natures: frozenset[str] = frozenset({"own_transfer", "card_payment", "internal"})
    large_threshold_cents: int = 1_000_000  # $10,000.00；严格大于才自动按非日常大额排除
    # 有熟食区的超市：小额消费可能是熟食，照常按杂货计入，只给一条合并提示（本人可设商户规则改到餐饮）
    deli_hint_merchants: tuple[str, ...] = ("T&T", "H Mart", "99 Ranch", "Whole Foods", "Wegmans")
    deli_hint_max_cents: int = 2_500
    refund_match_days: int = 120  # 退款自动配对：向前找同账户、同商户原支出的天数
    # 模型联网判断的商户类别：merchant_key → (类别, 餐饮渠道, 把握 0–1, 依据, 来源)。把握达到下限才直接归入。
    merchant_labels: dict = field(default_factory=dict)
    evidence: tuple = ()  # 订单邮件证据（Evidence），用于把银行一笔拆到各类别
    # 本人在订阅页的手动标记：((商户 key, stopped|active|ignore, 名称, monthly|annual|None, 金额美分, 标记日 ISO), …)
    subscription_marks: tuple = ()
    label_min_confidence: float = 0.7
    label_override_confidence: float = 0.85  # 推翻银行（Plaid）已给类别所需的把握

    def category_label(self, category: str) -> str:
        return CATEGORY_LABELS.get(category, category)

    def payee_category(self, party: str | None) -> tuple[str, str] | None:
        """返回 (匹配到的固定收款人, 类别)。"""
        got = _words(party)
        if not got:
            return None
        for name, category in self.fixed_payees.items():
            want = _words(name)
            if want and (got[:len(want)] == want or want[:len(got)] == got):
                return name, category
        return None

    def fingerprint(self) -> str:
        """规则内容的摘要：规则或本人配置变化时，即使交易没变也要重算并发布新版本。"""
        import hashlib
        import json
        payload = {"v": self.version, "payees": sorted(self.fixed_payees.items()),
                   "merchants": [(r.keyword, r.category, r.dining_channel, r.max_cents, r.source) for r in self.merchant_rules],
                   "multi_use": list(self.multi_use_merchants),
                   "sub_marks": [list(m) for m in sorted(self.subscription_marks)],
                   "self": sorted(self.self_names), "deli": [list(self.deli_hint_merchants), self.deli_hint_max_cents],
                   "refund_days": self.refund_match_days, "label_min": self.label_min_confidence, "label_override": self.label_override_confidence,
                   "labels": sorted((k, v[0], v[1], round(v[2], 2), v[4]) for k, v in self.merchant_labels.items()
                                    if v[0]),
                   "evidence": sorted(e.fingerprint() for e in self.evidence)}
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()[:12]

    def merchant_rule(self, text: str, amount_cents: int) -> MerchantRule | None:
        return next((r for r in self.merchant_rules if r.matches(text, amount_cents)), None)

    def multi_use(self, text: str | None) -> str | None:
        """商户属于多用途名单时返回名单里的名字（整词匹配）。"""
        got = f" {' '.join(_words(text))} "
        for name in self.multi_use_merchants:
            key = " ".join(_words(name))
            if key and f" {key} " in got:
                return name
        return None

    def label_for(self, *texts: str | None):
        """返回 (类别, 餐饮渠道, 把握, 依据, 来源) 或 None：按规范化商户名查模型或本人给的标签。"""
        for text in texts:
            key = merchant_key(text)
            if key and key in self.merchant_labels and self.merchant_labels[key][0]:
                return self.merchant_labels[key]
        # 本人确认的类别允许写短名：“Whole Foods”也能对上 “Whole Foods Market”
        for text in texts:
            key = merchant_key(text)
            if not key:
                continue
            for short, label in self.merchant_labels.items():
                if label[0] and label[4] == "user" and short and (key + " ").startswith(short + " "):
                    return label
        return None

    def deli_hint(self, merchant: str | None) -> str | None:
        """商户属于有熟食区的超市时，返回名单里的名字。"""
        got = " ".join(_words(merchant))
        for name in self.deli_hint_merchants:
            key = " ".join(_words(name))
            if key and (got == key or got.startswith(key + " ")):
                return name
        return None


def merchant_display(merchant: str | None) -> str | None:
    """构成里显示的商户名：去掉门店号、参考号等含数字的词和多余符号，例如 “T&T SUPERMARKET #12” → “T&T SUPERMARKET”。"""
    words = [w for w in re.split(r"\s+", (merchant or "").strip()) if w and not any(c.isdigit() for c in w)]
    name = " ".join(words).strip(" -*#")
    return name[:40] or None


def merchant_key(text: str | None) -> str:
    """规范化商户名：小写、去掉含数字的词（门店号、参考号），取前三个词。用于退款配对和待核实合并。"""
    words = [w for w in _words(text) if not any(c.isdigit() for c in w)]
    return " ".join(words[:3])


# 内置的常见商户名单（不含隐私），见 merchant_directory.py
from .merchant_directory import DIRECTORY as DEFAULT_MERCHANT_RULES, MULTI_USE  # noqa: E402


@dataclass(frozen=True)
class Evidence:
    """一封订单邮件解析出的结构化证据（不含邮件原文）。"""
    message_id: str
    merchant: str | None
    order_date: date | None
    total_cents: int | None
    items: tuple = ()   # ({name, amountCents, category, confidence}, …)

    def fingerprint(self) -> str:
        import json
        return json.dumps([self.message_id, self.total_cents, str(self.order_date),
                           [(i.get("category"), i.get("amountCents"), i.get("confidence")) for i in self.items]])


def rules_from_settings(settings, labels: dict | None = None, evidence: tuple = (), marks: tuple = (),
                        payees: dict | None = None) -> "Rules":
    defaults = Rules()
    configured = {**(defaults.fixed_payees if getattr(settings, "inherit_default_payees", True) else {}),
                  **parse_payees(getattr(settings, "ledger_fixed_payees", None))}
    fixed = dict(payees or {})          # 本人在网站对话里确认的收款人排在前面，优先命中
    for name, category in configured.items():
        fixed.setdefault(name, category)
    return Rules(
        merchant_labels=labels or {},
        subscription_marks=tuple(marks),
        evidence=tuple(evidence),
        label_min_confidence=getattr(settings, "ai_classify_min_confidence", None) or defaults.label_min_confidence,
        self_names=settings.self_names,
        fixed_payees=fixed,
        # 本人配置的规则在前，优先命中；内置常见商户名单兜底
        merchant_rules=parse_merchant_rules(getattr(settings, "ledger_merchant_rules", None))
        + parse_merchant_rules(DEFAULT_MERCHANT_RULES, "directory"),
        multi_use_merchants=MULTI_USE,
        deli_hint_merchants=tuple(x.strip() for x in settings.ledger_deli_hints.split(",") if x.strip())
        if getattr(settings, "ledger_deli_hints", None) else defaults.deli_hint_merchants,
        deli_hint_max_cents=getattr(settings, "ledger_deli_hint_max_cents", None) or defaults.deli_hint_max_cents,
    )


GROCERY_BREAKDOWN = {
    "weee!": "Weee!",
    "trader joe's": "Trader Joe’s",
    "trader joe’s": "Trader Joe’s",
    "whole foods": "Whole Foods",
    "whole foods market": "Whole Foods",
}
AMAZON_GROCERY_LABEL = "有杂货标识的 Amazon"
OTHER_GROCERY_LABEL = "其他已核实杂货"
DINING_BREAKDOWN = {"restaurant": "餐厅", "delivery": "外卖", "treats": "甜品茶饮"}
UNKNOWN_CHANNEL_LABEL = "渠道待核实"


def is_amazon(merchant: str | None) -> bool:
    return bool(merchant) and merchant.strip().lower().startswith("amazon")


# 专门的甜品、茶饮、零食商户（requirements.md §4）。按标准化后的商户名完整匹配。
DESSERT_MERCHANTS = {
    "mellow mellow": "Mellow Mellow",
    "吃茶三千": "吃茶三千",
    "chicha san chen": "吃茶三千",
    "喜茶": "喜茶",
    "heytea": "喜茶",
}
SHOPPING_AMAZON_LABEL = "Amazon 非杂货网购"
SHOPPING_ONLINE_LABEL = "其他网购"
SHOPPING_IN_STORE_LABEL = "线下购物"


DELIVERY_PLATFORMS = ("doordash", "uber eats", "ubereats", "grubhub", "caviar", "postmates", "seamless")


def is_delivery_platform(merchant: str | None) -> bool:
    name = (merchant or "").strip().lower()
    return any(name.startswith(p) for p in DELIVERY_PLATFORMS)


def is_dessert_merchant(merchant: str | None) -> bool:
    return (merchant or "").strip().lower() in DESSERT_MERCHANTS


# 甜品茶饮（并入餐饮的细分）：奶茶、茶饮、咖啡、饮料、甜品、烘焙、甜甜圈、冰淇淋、零食
TREATS_PATTERN = re.compile(
    r"boba|bubble tea|milk ?tea|tea ?house|\btea\b|coffee|caf[eé]\b|espresso|starbucks|peet'?s|dunkin|"
    r"philz|blue bottle|donut|doughnut|bakery|bakehouse|patisserie|p[aâ]tisserie|dessert|sweets?\b|ice ?cream|gelato|"
    r"creamery|frozen yogurt|froyo|yogurt|juice|smoothie|kung ?fu tea|gong ?cha|sharetea|tiger sugar|chatime|"
    r"tp ?tea|85 ?c\b|paris baguette|tous les jours|cookie|crepe|mochi|macaron|chocolate|candy|奶茶|茶饮|甜品|咖啡",
    re.IGNORECASE,
)


def is_treats(merchant: str | None, description: str | None = None) -> bool:
    if is_dessert_merchant(merchant):
        return True
    return bool(TREATS_PATTERN.search(merchant or "") or TREATS_PATTERN.search(description or ""))


def is_delivery(merchant: str | None, description: str | None = None) -> bool:
    if is_delivery_platform(merchant):
        return True
    text = (description or "").strip().lower()
    return text.startswith("dd *") or any(p in text for p in DELIVERY_PLATFORMS)


def breakdown_label(category: str, merchant: str | None, dining_channel: str | None,
                    purchase_channel: str | None = None) -> str | None:
    """分类构成细则：杂货按商户、餐饮按餐厅/外卖、购物按渠道拆分；其他类别不拆。"""
    if category == "groceries":
        if is_amazon(merchant):
            return AMAZON_GROCERY_LABEL
        known = GROCERY_BREAKDOWN.get((merchant or "").strip().lower())
        return known or merchant_display(merchant) or OTHER_GROCERY_LABEL
    if category == "dining":
        if not dining_channel and is_delivery_platform(merchant):
            dining_channel = "delivery"  # 外卖平台商户名是可靠依据
        elif not dining_channel and is_treats(merchant):
            dining_channel = "treats"
        return DINING_BREAKDOWN.get(dining_channel or "", UNKNOWN_CHANNEL_LABEL)
    if category == "shopping":
        if is_amazon(merchant):  # 进入购物的 Amazon 必然是非杂货订单
            return SHOPPING_AMAZON_LABEL
        if purchase_channel == "online":
            return SHOPPING_ONLINE_LABEL
        if purchase_channel == "in_store":
            return SHOPPING_IN_STORE_LABEL
        return UNKNOWN_CHANNEL_LABEL
    return None
