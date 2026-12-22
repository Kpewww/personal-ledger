# 后端工作区（apps/api）

FastAPI + SQLAlchemy。本地默认用 SQLite，生产建议 PostgreSQL（两者共用同一套 Alembic 迁移，已在 PostgreSQL 16 上验证）。服务实现 [OpenAPI v1](../../contracts/openapi.yaml)；业务规则以 [requirements.md](../../requirements.md) 为准。数据源调查见 [docs/source-research.md](docs/source-research.md)。

## 一条命令启动（合成数据）

需要 [uv](https://docs.astral.sh/uv/)。从仓库根目录运行：

```sh
uv run --project apps/api finance-api dev
```

这条命令依次执行迁移、导入 `fixtures/demo/snapshot.json`（发布前先核账）、清空演示用户的作业与问答，然后在 `http://127.0.0.1:8000/api/v1` 以演示模式启动。演示模式下未登录请求视为合成用户 `demo-user`，并接受 `X-Demo-Scenario` 请求头，与 `tools/mock_api.py` 的行为一致。前端只需把代理目标从 4100 改成 8000。

改用 PostgreSQL 时设置 `DATABASE_URL`：

```sh
DATABASE_URL=postgresql+psycopg://USER@HOST:5432/DBNAME uv run --project apps/api finance-api dev
```

## 独立核账

```sh
uv run --project apps/api finance-api reconcile
```

这条命令不依赖服务和数据库，直接从快照重算并打印周、月、分类、构成、逐日累计、余额和每笔交易的判定依据，再执行对账恒等式。数据库里已有同一版本时，还会逐分比对。也可以给出其他快照路径：`finance-api reconcile path/to/snapshot.json`。

首个验收例为 3 月 1–6 日累计 $100.00、正扇区 $115.00、负分类 −$5.00、Zelle $10.00。这些数字由 28 笔合成原始交易（含 1–2 月历史、待入账转入账、UTC→PT 跨日、信用卡还款、本人互转和跨月退款）经记账引擎算出，结果与 `contracts/examples/dashboard.json`、`subscriptions.json` 逐字段相等。

## 测试

```sh
uv run --project apps/api pytest apps/api/tests
```

另用仓库的契约校验对本地服务原样对测（先在另一个终端运行 `finance-api dev`）：

```sh
uv run --project apps/api python tools/check_contract.py --fixture-port 8000
```

此模式会写入并删除合成问答。重复对测前重启 `finance-api dev`，或运行 `finance-api reset-demo`。

## 命令

| 命令 | 作用 |
| --- | --- |
| `finance-api migrate` | 执行 Alembic 迁移 |
| `finance-api import-demo` | 导入合成快照（测试身份 `demo-user`；生产环境拒绝导入） |
| `finance-api import-snapshot PATH --user ID` | 导入本人核对过的快照。快照放在不入库的 `/local-snapshots/` |
| `finance-api reconcile [PATH]` | 独立重算并核账 |
| `finance-api create-session --user ID` | 签发会话 cookie，供本地登录（生产登录方式待定，见下） |
| `finance-api reset-demo` | 清除演示用户的作业、幂等记录和问答 |
| `finance-api serve` / `dev` | 启动服务；`dev` = 迁移 + 导入合成数据 + 演示模式 |

## 端点（前缀 `/api/v1`）

| 端点 | 状态 |
| --- | --- |
| `GET /dashboard[?version=]` | ✓ 最新已提交版本或指定版本；已回收的版本返回 409 `VERSION_EXPIRED` |
| `GET /subscriptions?version=` | ✓ 与看板同一版本；缺版本 400 |
| `GET /reports`、`GET /reports/{id}` | ✓ 冻结报告：导入时或报告作业验收时整份存档，新版本不会改动它 |
| `GET /report-jobs`、`GET /report-jobs/{id}`、`POST …/authorize`、`POST …/approve` | ✓ 周报/月报作业：Plan → 放行（先同步银行、按期末重算、核账）→ 草稿（博客式简报 + 可疑支付提示）→ 验收冻结。见下文“报告作业” |
| `POST /sync-jobs`、`GET /sync-jobs/{id}` | ✓ 幂等；连续点击合并为同一作业；限频返回 429；不支持的连接返回 409 `UNSUPPORTED`。快照来源立即返回 `no_changes`，Plaid 作业在第二个 PR 实现 |
| `POST /analysis/ask` | 演示：对“分类图与净消费差异”这一类问题，用账本字段生成确定性回答；其余问题返回 503 `AI_UNAVAILABLE`。模型尚未接入 |
| `POST /connections/link-token`、`POST /connections/exchange`、`DELETE /connections/{id}` | ✓ 连接银行（契约见 PR #5）。新建、update mode 重新授权、撤销；public token 一次性（服务端只存哈希）；首批数据未就绪时后台自动重试 |
| `GET/POST /analyses`、`GET/DELETE /analyses/{id}` | ✓ 持久化。ChatGPT 来源的保存会把证据逐项与该版本账本比对，不一致时拒绝 |

所有 `/api/` 响应都带 `Cache-Control: private, no-store`。错误统一为 `{code, message}`，参数错误也返回 400 而不是 422。

## 结构

```
src/finance_api/
  ledger/model.py          标准化输入（交易方向沿用 Plaid：正数为流出）
  ledger/rules.py          口径表：固定收款人、杂货/餐饮构成、$10,000 阈值
  ledger/classify.py       逐笔判定（spend/refund/split/ignored/excluded/pending/superseded/review）及依据
  ledger/engine.py         周/月合计、分类、同期序列、历史平均、余额与覆盖
  ledger/subscriptions.py  月付/年付/取消/停扣识别
  ledger/checks.py         发布前核账（任一恒等式失败就不发布）
  sources/plaid_sync.py    /transactions/sync 落地：整轮事务、cursor 比较交换、分页变化重来、webhook 去重、Plaid→账本映射
  store.py                 版本发布、保留/回收、冻结报告
  services.py              幂等、同步作业、问答与已存分析
  reports/                 到期周期、可疑支付提示、模板简报、可选模型措辞、报告作业状态机
  api/                     HTTP、身份、错误
migrations/                Alembic
fixtures/demo/snapshot.json  合成原始交易（全部虚构）
```

## Plaid Sandbox

项目自有的 Plaid 接入（不复用 Finances 授权）。Sandbox 只用于测试身份，数据全部是 Plaid 的模拟数据。

```sh
export PLAID_ENV=sandbox PLAID_CLIENT_ID=<你的 client_id> PLAID_SECRET=<secret 或 proxy-injected>
export TOKEN_ENCRYPTION_KEY=$(uv run --project apps/api finance-api gen-key)
uv run --project apps/api finance-api migrate
# 无界面建立 First Platypus Bank Item 并首次同步（默认 user_good；可加 --username user_transactions_dynamic）
uv run --project apps/api finance-api plaid-sandbox-link --user sandbox-user
uv run --project apps/api finance-api plaid-status --user sandbox-user
uv run --project apps/api finance-api plaid-sync --connection <连接 ID>
```

带界面的 Link：启动 `finance-api serve`，用 `finance-api create-session --user sandbox-user` 拿 cookie 后打开 `/dev/plaid/link`。这是临时测试页，只在非生产且 `PLAID_ENV=sandbox` 时存在，调用的是正式的 `/api/v1/connections/*`；前端正式界面由 `apps/web` 实现。

| 环节 | 实现 |
| --- | --- |
| 凭据 | `PLAID-CLIENT-ID` / `PLAID-SECRET` 请求头，不写入请求体或日志 |
| access token | 交换后立即用 `TOKEN_ENCRYPTION_KEY`（Fernet）加密存入 `connections.access_token_enc`；API 响应、日志和审计记录都不含 token |
| 同步 | 一次同步 = `/transactions/sync` 整轮分页 + `/accounts/get` + `/item/get` + 核账发布，在同一事务里完成；失败则全部回滚并保留上一个版本，连接标记为 `reauth_required` 或 `failed` |
| 版本 | 数据（交易、余额、覆盖、来源时间、截止日）不变时作业返回 `no_changes`，版本不变；有变化时发布 `connected-<截止日>-<摘要>` |
| 覆盖 | 起点取较晚者：`HISTORICAL_UPDATE_COMPLETE` 时为连接日 − days_requested（`INITIAL_UPDATE_COMPLETE` 时为 − 30 天），以及有交易的各现金/信用卡账户最早交易日中的最晚者（贷款账户不计）。终点为 `last_successful_update` 的 PT 日期前一天。依据见 DEVLOG 的 Sandbox 实测 |
| 贷款账户 | 自身流水（还款入账、利息、放款）只通过余额体现，不进消费或待核实 |
| Webhook | `POST /webhooks/plaid`：校验 ES256 JWT（kid 取 key、5 分钟、请求体 SHA-256），同一签名请求重放直接忽略；`SYNC_UPDATES_AVAILABLE` 触发同步，已有排队作业时合并；`ITEM` 错误标记重授权 |
| OAuth 机构 | 未配置 `PLAID_REDIRECT_URI` 时，Plaid 在弹出窗口完成 OAuth（Sandbox 已在浏览器里实测）。配置后改为跳离本站再回到前端根路径；该地址须先在 Plaid 后台 Allowed redirect URIs 登记，否则 Plaid 返回 `INVALID_FIELD` |
| 首次使用 | 本人还没有任何版本时，`GET /dashboard` 发布空的初始看板（无连接、覆盖不可用、金额为 null），让前端能显示“连接银行” |
| 后台作业 | 意外异常一律记为失败；服务启动时把遗留的排队中、运行中作业标为失败；超过 10 分钟没有进展的作业不再合并 |
| 「向银行请求更新」 | 仅 `PLAID_REFRESH_ENABLED=true` 的连接 `canRequestUpdate=true`，先调 `/transactions/refresh` 再同步；否则维持 409 `UNSUPPORTED` |

## 报告作业

| 环节 | 实现 |
| --- | --- |
| Plan | Vercel Cron 每天 15:10 UTC（PT 早上）调用 `GET /internal/cron/reports`，须带 `Authorization: Bearer $CRON_SECRET`，否则 401；不配置 `CRON_SECRET` 时该端点一律 401。按 PT 日期给最近到期的周报（周六 → 截至周五的 7 天）和月报（1 日 → 上一个完整月）各建一项 Plan；已有作业或已冻结报告的期不重复建，未放行的旧 Plan 标为 `superseded`。不读新交易、不调模型 |
| 放行 | `authorize` 只改状态并写审计；后台（无服务器部署则在请求内）先同步各 Plaid 连接，再以报告期末为截止重算看板、核账。看板口径与 `GET /dashboard` 完全相同，“最新版本”不受影响。数据未覆盖到期末、固定快照没有逐笔来源、核账失败时为 `check_failed`（“试跑未通过”）。超过 10 分钟未完成的生成判为失败 |
| 提示 | `reports/alerts.py`：大额（≥ $300 或 ≥ 商户中位数 3 倍）、3 天内同额重复、首次出现的商户 ≥ $100、固定周期扣款变化、退款未配对、类别比平时高 50% 且多 $50。阈值在 `AlertRules` |
| 简报 | `reports/brief.py`：服务端先把金额格式化成事实表，文稿只能用 `{{名字}}` 引用。规则稿总是可用；配置了模型时先请模型措辞，任何自写数字、符号、未知引用、缺少必备段落或超长都会让模型稿作废，回退规则稿并在作业 `message` 说明 |
| 模型 | `reports/llm.py`：按顺序尝试，前一个失败或稿子没通过校验才用下一个：① OpenAI Responses API（`POST /v1/responses`，JSON 模式，`OPENAI_API_KEY` 或 `OPENAI_API`，默认 `gpt-6.2-sol`、`reasoning.effort=low`，可用 `OPENAI_MODEL` / `OPENAI_REASONING_EFFORT` 改；同时配了 `NEON_AI_GATEWAY_TOKEN` 和 `NEON_AI_GATEWAY_BASE_URL` 就改走 Neon AI Gateway（`<分支网关地址>/openai/v1`），模型用 `NEON_AI_GATEWAY_MODEL`，不设就把 `OPENAI_MODEL` 换成 Neon 目录写法（去掉前缀、点改横线），费用从 Neon 的 AI 预付额度扣，删掉这两个变量就回到直连 OpenAI。finance-prod 的 production 分支网关目录里有 `gpt-6-2-sol`，Responses 路由支持 `web_search`；`tools/neon_ai_gateway_check.mjs` 可列出分支上的模型，并发一次测试调用。商户识别、订单邮件解析和网站对话用的是同一组设置）；② OpenAI 兼容 `/chat/completions`（`LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`，或只配 `DEEPSEEK_API_KEY`：`https://api.deepseek.com`、`deepseek-v4-pro`、`reasoning_effort=low`）；③ 规则稿。单次超时 45 秒，`max_tokens` 4000，空白或坏 JSON 重试一次；所有模型调用（含放行时的银行同步）共用 `LLM_BUDGET_SECONDS`（默认 50 秒），剩余不足 12 秒就不再发起。草稿的 `generator.model` 记录实际执笔的模型，作业说明会写出没被采用的模型和原因。口吻是管家当面口头汇报，称呼由 `REPORT_ADDRESS` 设定（默认“先生”）；文稿里出现中文写的金额、百分比或“本期 / 这期 / 上期”也会作废。只发送事实表：金额、类别、可选的商户名（`LLM_SEND_MERCHANTS`）；不发账户、机构、账号、交易或版本 ID。查看报告不会触发模型 |
| 验收 | 只接受草稿；写入不可变 `FrozenReport`，ID 为 `w|m-<期末>-r<修订>-<用户摘要>`。同一期再次放行、验收得到下一修订号，旧报告不变。Plan、放行、草稿、失败、验收都写审计日志 |

## 身份与隐私

- 生产（`APP_ENV=production`）只接受 `finance_session` cookie 对应、且等于 `OWNER_USER_ID` 的本人。测试身份、演示模式和 `X-Demo-Scenario` 在生产中一律无效；同时开启 `DEMO_MODE` 时进程直接拒绝启动。
- 会话 token 只存 SHA-256 哈希。银行 access token 只以加密密文入库，密钥来自环境变量 `TOKEN_ENCRYPTION_KEY`。
- 生产的登录方式（passkey、邮件链接或托管平台的访问控制）尚未确定，需要单独的小契约 PR（例如 `POST /session`）。

## 未完成与未验证

- Plaid 客户端、交换、同步作业和 webhook 签名校验已实现，并在真实 Sandbox（First Platypus Bank，`user_transactions_dynamic`）完成无界面端到端验收，结果见 `DEVLOG.md`。Link 界面与 update mode 重授权尚未在浏览器里实测。
- webhook 需要公网 HTTPS 地址才能被 Plaid 投递，本地开发容器没有，因此真实投递未实测。
- Chase/BoA 的字段精度、入账时间、余额时间、覆盖范围：全部未实测。
- 模型问答、OAuth 私有 MCP：后续阶段。
- 报告作业：半年、年度附加章节尚未生成；模型措辞只用脚本化假接口测试过，真实 DeepSeek 调用见 DEVLOG。
