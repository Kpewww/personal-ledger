"""可选的模型措辞：首选 OpenAI（Responses API），备选 OpenAI 兼容的 /chat/completions（DeepSeek）。

只发送事实表（已格式化的金额与类别、可选的商户名）和写作要求；不发账户、机构、账号或交易 ID。
模型只负责措辞：返回的 JSON 用 {{名字}} 引用数字，由 brief.render 校验后填入。
"""
from __future__ import annotations

import json
import logging
import time
from typing import Protocol

import httpx

from .brief import DEFAULT_ADDRESS, SLOTS, SLOT_HEADINGS

logger = logging.getLogger("finance_api.reports")

STYLE = """你是{who}的私人管家，像《蝙蝠侠》里的阿尔弗雷德：跟了{who}很多年，可靠、专业，说话体贴有分寸，偶尔带一点克制的英式幽默。现在你当面向{who}口头汇报{this}的账。

怎么说话
- 就是当面说话的样子：短句、口语，用第一人称“我”，称呼对方“{who}”或“您”。开场白先叫一声“{who}”。
- 先说结论和数字，再说原因。每段一到两句，不铺垫、不总结。
- 只说事实里有的东西。可以有一句贴心的观察或提醒，但不说教，不给理财、投资建议，不夸张，不煽情，不猜测原因。
- 说时间只用“{this}”“{last}”“{next}”，或者引用日期占位符。绝对不要说“本期”“这期”“上期”“同期”——听的人分不清是哪段时间。
- 不要 AI 腔。下面这些一个都不要出现：总的来说、总体而言、整体来看、值得注意的是、值得一提的是、综上所述、让我们、希望这份报告、不仅……而且……、首先……其次……、感叹号、emoji、反问句、排比句，以及“稳健”“亮眼”“理性消费”“财务健康”这类空话。

格式（严格遵守）
- 只输出一个 JSON 对象：{{"lede": str, "sections": [{{"slot": str, "heading": str, "body": str}}]}}。标题由服务器按日期生成，你不用写。
- lede：开场白，一到两句，把最重要的数字先说出来。
- slot 只能从下面选，按这个顺序，每个最多一次；spending 必须有；事实里有 alert_count 时必须有 watch：
{slots}
- heading 是口语的小标题，不超过八个字。
- 金额、百分比、笔数、日期、商户名、类别名一律写成占位符 {{{{名字}}}}，名字只能用“事实”里给出的。服务器会把占位符换成账本里的真实数字并加粗显示。
- 绝对不要自己写阿拉伯数字、中文数字的金额（比如“一百块”）、$、%、“百分之”。

示例（只示意语气和占位符写法，事实和你拿到的不同）
好的写法：
{{"lede": "{who}，{this}一共花了 {{{{net}}}}，比{last}多了 {{{{change_amount}}}}，多出来的大半在吃上。",
 "sections": [
  {{"slot": "spending", "heading": "先说总数", "body": "各类加起来 {{{{category_net}}}}，朋友转回来的 {{{{zelle_split}}}} 已经扣掉了，您自己承担 {{{{net}}}}。"}},
  {{"slot": "categories", "heading": "钱去哪儿了", "body": "{{{{cat_1}}}}花了 {{{{cat_1_amount}}}}，占了 {{{{cat_1_share}}}}，{last}只有 {{{{cat_1_prev_amount}}}}。单笔最大的是 {{{{big_date}}}}在{{{{big_merchant}}}}的 {{{{big_amount}}}}。"}},
  {{"slot": "watch", "heading": "有几笔请您过目", "body": "有 {{{{alert_count}}}}我觉得您最好亲自看一眼，尤其是{{{{alert_top_merchant}}}}那笔 {{{{alert_top_amount}}}}。"}},
  {{"slot": "closing", "heading": "最后", "body": "就这些，{who}。{next}我再来汇报。"}}]}}
不好的写法（AI 腔、用了“本期”、自己写了数字）：
{{"lede": "总的来说，本期消费表现稳健，值得注意的是餐饮支出上升了30%！"}}"""


class Provider(Protocol):
    name: str

    def write(self, facts: dict, deadline: float | None = None) -> dict: ...


class LlmUnavailable(RuntimeError):
    pass


def build_messages(facts: dict) -> list[dict]:
    ctx = facts["context"]
    words = ctx.get("时间说法") or {"this": "这周", "last": "上周", "next": "下周"}
    slots = "\n".join(f"  - {s}（参考小标题：{SLOT_HEADINGS[s]}）" for s in SLOTS)
    system = STYLE.format(who=ctx.get("address") or DEFAULT_ADDRESS, this=words["this"], last=words["last"],
                          next=words["next"], slots=slots)
    payload = {"事实": facts["values"], "说明": ctx}
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": f"这是{words['this']}的账目事实，请写成 json 格式的汇报稿，只输出 json。\n"
                                    + json.dumps(payload, ensure_ascii=False)},
    ]


MIN_ATTEMPT_SECONDS = 12.0  # 剩余时间不够一次像样的调用就不再发起


def _parse_json(content) -> dict:
    if not isinstance(content, str) or not content.strip():
        raise LlmUnavailable("模型返回空白内容")   # DeepSeek：识别不成 JSON 时会返回空白
    try:
        data = json.loads(content)
    except ValueError as error:
        raise LlmUnavailable("模型返回的不是有效 JSON") from error
    if not isinstance(data, dict):
        raise LlmUnavailable("模型返回的不是 JSON 对象")
    return data


class _HttpProvider:
    """公共部分：超时受总截止时间约束；空白或坏 JSON 时在时间允许的情况下重试一次。"""
    path = ""

    def __init__(self, base_url: str, api_key: str, model: str, *, timeout: float = 45.0, max_tokens: int = 4000,
                 reasoning_effort: str | None = None, transport: httpx.BaseTransport | None = None,
                 retry_if_faster_than: float = 20.0):
        self.base_url, self.api_key, self.name = base_url.rstrip("/"), api_key, model
        self.timeout, self.max_tokens, self.transport = timeout, max_tokens, transport
        self.reasoning_effort, self.retry_if_faster_than = reasoning_effort, retry_if_faster_than

    def _body(self, facts: dict) -> dict:
        raise NotImplementedError

    def _content(self, data: dict) -> str:
        raise NotImplementedError

    def _timeout(self, deadline: float | None) -> float:
        if deadline is None:
            return self.timeout
        left = deadline - time.monotonic()
        if left < MIN_ATTEMPT_SECONDS:
            raise LlmUnavailable("剩余时间不足，没有调用")
        return min(self.timeout, left)

    def _once(self, body: dict, deadline: float | None) -> dict:
        timeout = self._timeout(deadline)
        try:
            with httpx.Client(timeout=timeout, transport=self.transport) as client:
                r = client.post(f"{self.base_url}{self.path}", json=body,
                                headers={"Authorization": f"Bearer {self.api_key}"})
        except httpx.HTTPError as error:
            raise LlmUnavailable(f"模型请求失败：{type(error).__name__}") from error
        if r.status_code != 200:
            raise LlmUnavailable(f"模型返回 HTTP {r.status_code}")
        try:
            data = r.json()
            content = self._content(data)
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise LlmUnavailable("模型返回格式不对") from error
        return _parse_json(content)

    def write(self, facts: dict, deadline: float | None = None) -> dict:
        body = self._body(facts)
        started = time.monotonic()
        try:
            return self._once(body, deadline)
        except LlmUnavailable as error:
            # 空白或坏 JSON 重试一次；第一次已经很慢、HTTP 错误或时间不够就不再重试
            if time.monotonic() - started > self.retry_if_faster_than or "HTTP" in str(error) or "时间" in str(error):
                raise
            logger.warning("%s 第一次失败（%s），重试一次", self.name, error)
            return self._once(body, deadline)


class OpenAICompatProvider(_HttpProvider):
    """OpenAI 兼容的 /chat/completions（DeepSeek 等）。"""
    path = "/chat/completions"

    def _body(self, facts: dict) -> dict:
        body = {"model": self.name, "messages": build_messages(facts), "temperature": 1.0,
                "max_tokens": self.max_tokens, "response_format": {"type": "json_object"}}
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        return body

    def _content(self, data: dict) -> str:
        return data["choices"][0]["message"]["content"]


class OpenAIResponsesProvider(_HttpProvider):
    """OpenAI 官方推荐的 Responses API（POST /v1/responses），JSON 模式输出。"""
    path = "/responses"

    def _body(self, facts: dict) -> dict:
        system, user = build_messages(facts)
        body = {"model": self.name, "instructions": system["content"],
                "input": [{"role": "user", "content": user["content"]}],
                "max_output_tokens": self.max_tokens, "text": {"format": {"type": "json_object"}},
                "store": False}
        if self.reasoning_effort:
            body["reasoning"] = {"effort": self.reasoning_effort}
        return body

    def _content(self, data: dict) -> str:
        if data.get("status") not in (None, "completed"):
            reason = (data.get("incomplete_details") or {}).get("reason") or data.get("status")
            raise LlmUnavailable(f"模型没有写完（{reason}）")
        texts = [part.get("text", "") for item in data["output"] if item.get("type") == "message"
                 for part in item.get("content", []) if part.get("type") == "output_text"]
        return "".join(texts)


def providers_from_settings(settings) -> list[Provider]:
    """按顺序返回可用的写稿模型：OpenAI 在前，DeepSeek（LLM_*）其次；都没配置就是空列表（用规则稿）。"""
    chain: list[Provider] = []
    if settings.openai_api_key and settings.openai_model:
        chain.append(OpenAIResponsesProvider(settings.openai_base_url, settings.openai_api_key, settings.openai_model,
                                             reasoning_effort=settings.openai_reasoning_effort))
    if settings.llm_base_url and settings.llm_api_key and settings.llm_model:
        chain.append(OpenAICompatProvider(settings.llm_base_url, settings.llm_api_key, settings.llm_model,
                                          reasoning_effort=settings.llm_reasoning_effort))
    return chain


def provider_from_settings(settings) -> Provider | None:
    """兼容旧调用：返回首选模型。"""
    chain = providers_from_settings(settings)
    return chain[0] if chain else None
