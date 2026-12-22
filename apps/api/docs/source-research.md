# 数据源调查与来源矩阵（D0）

调查日期 2026-11-18。结论分三档：**文档证据**（官方页面原文）、**二手资料**（媒体或第三方，未经官方确认）、**未实测**（本仓库没有在任何真实或 Sandbox 环境跑过）。本 PR 没有任何 Plaid 或银行凭据，因此表中所有银行行为均为“未实测”。

## 1. ChatGPT Finances 授权能否被独立 App 复用

| 问题 | 结论 | 证据等级 |
| --- | --- | --- |
| Finances 是什么 | ChatGPT 内的个人理财功能，通过 Plaid 连接银行；用户在侧栏或输入 “@Finances, connect my accounts” 连接。2026-05 以美国 Pro 预览上线，随后扩展到更多美国用户 | 二手资料（TechCrunch 2026-05-15；搜索摘要提到 2026-10 的扩展更新） |
| 读取范围 | 余额、交易、投资、负债，只读，看不到完整账号，不能转账 | 二手资料 |
| 断开与删除 | Settings > Apps > Finances 断开；TechCrunch 称断开后 30 天内删除已同步数据（另有第三方说立即删除，说法冲突） | 二手资料 |
| **是否有 API / 导出 / MCP / Apps SDK 让第三方 App 读取 Finances 数据或复用其 Plaid 连接** | **没有找到任何公开途径。** 抓取到的资料都没有提到开发者入口。Plaid 的 access token 属于 OpenAI 的 Plaid 客户身份，按 Plaid 的模型，其他 Plaid 客户（本项目）无法使用该 token | 未实测；OpenAI 帮助中心与发布页抓取返回 HTTP 403，**官方原文未读到** |

**工作结论**：在拿到官方可复用途径之前，按“不可复用”设计。对话报告继续在 ChatGPT 内用 Finances；独立 App 走两条路：

1. **已核对快照**（本 PR 已实现）：本人把核对过的数据导出成 `fixtures/demo/snapshot.json` 同格式的 JSON，放在不入库的 `/local-snapshots/`，用 `finance-api import-snapshot` 导入。快照标 `sourceMode=verified_snapshot` 与截止日。
2. **Plaid Link**（本项目自己的 Plaid 客户身份）：用户在 App 里重新授权 Chase/BoA。这意味着同一家银行会同时授权给 OpenAI 和本项目两个 Plaid 客户。

需要你确认的一点：你的 ChatGPT 里 Finances 是否提供任何“导出 / 下载 / 分享给其他 App”的入口。如果有，告诉我入口名称，我据此做导入适配器。

## 2. Plaid（文档证据，Sandbox 与真实银行均未实测）

| 能力 | 文档说法 | 对本项目的处理 |
| --- | --- | --- |
| 增量同步 | `/transactions/sync`：首次不带 cursor，之后只返回该 cursor 之后的变化；循环到 `has_more=false`；`count` 默认 100、最大 500 | `sources/plaid_sync.py`：整轮取完才在一个事务里落库并推进 cursor |
| 分页期间变化 | `TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION`：必须从本轮第一页的 cursor 整轮重来，不能只重试失败的那一页 | 已实现并测试（`test_mutation_during_pagination_restarts_from_first_cursor`） |
| pending → posted | pending 的 id 出现在 `removed`，posted 出现在 `added` 并带 `pending_transaction_id`；两者可能不在同一页；pending 的金额和名称可能变化 | 按 `pending_transaction_id` 取代，不靠金额相等去重 |
| 日期字段 | `date`：pending 时为发生日、posted 时为入账日；`authorized_date`；`datetime` / `authorized_datetime` 为 UTC，**可能是 00:00:00 之类的默认时间** | 默认只用 `date`（仅日期，不补午夜）。Sandbox 实测 410 笔的 `datetime` 全部为空 |
| 历史深度 | `days_requested` 默认 90 天，最大 730 天；Item 建立后不能再加长，只能删除重连 | 首次 Link 时设 730 |
| 银行更新频率 | 生产环境“通常每天 1–4 次，因机构而异” | 看板写明交易源时间，不写“刚刚更新” |
| 交易源更新时间 | `/item/get` 的 `status.transactions.last_successful_update`：**每次成功联系机构都会推进，即使没有新数据**；另有 `last_failed_update` | 映射到 `transactionSourceUpdatedAt`；失败时保留上次成功时间 |
| 余额时间 | `balances.last_updated_datetime` 只对 Capital One、Apple Card 返回，其他机构为空；`/accounts/get` 免费、返回缓存，带 Transactions 的 Item 通常每天更新一次 | Chase/BoA 的 `balanceAsOf` 预计为 null，界面显示“未提供” |
| 信用卡余额方向 | 信用卡 `current` 为正表示欠款；交易 `amount` 为正表示流出 | 已在 `Account.position_cents` 按卡规范化（`owed_positive`） |
| 实时余额 | `/accounts/balance/get` 按次计费 | 首版不用 |
| 按需刷新 | `/transactions/refresh`：需另行申请的附加能力，按次计费；Capital One 非存款账户不支持；通常 10 秒内，有时 30 秒以上 | 对应“向银行请求更新”；`canRequestUpdate` 只在已开通时为 true |
| Webhook | `SYNC_UPDATES_AVAILABLE`（含 `initial_update_complete` / `historical_update_complete`）；需要先调用一次 `/transactions/sync` 才会开始收到 | 正文哈希去重（已实现）；签名（Plaid-Verification JWT）校验放到第二个 PR |
| Sandbox | 免费，Item 数量不限，30 天后过期（`ITEM_LOGIN_REQUIRED`）；默认账号 `user_good` / `pass_good`；`user_transactions_dynamic` 每次 refresh 产生新交易；可用 `/sandbox/transactions/create` 造交易、`/sandbox/item/fire_webhook` 触发 webhook | 第二个 PR 用它做契约对照 |
| Sandbox 能否代表 Chase/BoA | 文档明确说 Sandbox “不一定反映机构特有行为”，OAuth 机构统一使用一个通用流程 | **不把 Sandbox 结果当作 Chase/BoA 的结论** |
| Chase / BoA 接入条件 | 已弃用的 Limited Production 页写明：访问 BoA、Chase、Wells Fargo 需要完成至少一个产品的完整生产审批，并完成 OAuth 注册 | 未实测；审批耗时文档未写 |

### 计费模型（文档证据）

- **按月订阅**（每个 Item 只要 access token 有效就收费，即使不调用；按 UTC 自然月，不按天折算；`/item/remove` 停止计费）：Transactions、Recurring Transactions、Liabilities、Investments。
- **按次**：`/transactions/refresh`、`/accounts/balance/get` 等。
- **免费**：`/item/get`、`/accounts/get`、机构查询。
- **套餐**：Trial（免费，生产环境最多 10 个 Item，含 Transactions Refresh，适用于 2026-04-15 及之后创建的美国/加拿大团队）、Pay-as-you-go（按月、无承诺）、Growth（12 个月承诺）、Custom。
- **具体美元单价不公开**。文档原话是价格表不在文档中，Pay-as-you-go 的单价在生产申请的最后一页显示。第三方网站报价互相矛盾（例如 Transactions 每账户每月 $0.25，或每次调用 $0.30–$0.60），**不作为依据**。

### 月度费用测算（2 家银行 = 2 个 Item，1 人）

| 项目 | 档 A：每天 0 次手动更新、0 次问答 | 档 B：每天 1 次手动更新、5 次问答 |
| --- | --- | --- |
| Plaid Transactions 订阅 | 2 × P_txn | 2 × P_txn |
| Plaid 按需刷新 | 0 | 约 30 次/月 × 2 个 Item × P_refresh（若每次刷新两家银行） |
| Plaid 余额 | 0（`/accounts/get` 免费） | 0 |
| OpenAI 问答 | 0 | 约 150 次/月 × 每次 token 用量 × 单价，设 $5 提醒、$10 停止新请求 |
| 本地开发 | $0 | $0 |

- **若 Trial 计划覆盖 Chase 和 BoA**，两项 Plaid 费用都是 $0（2 个 Item 在 10 个以内，且含 Refresh）。这是成本上最关键、也最需要你在 Plaid Dashboard 确认的一点。
- P_txn、P_refresh 要等你注册 Plaid 账户后在 Dashboard 或生产申请页读到，我再填入。
- 托管（API + PostgreSQL + 备份）取决于部署选择，第二个 PR 前给出具体报价。

## 3. 来源矩阵（截至本 PR）

| 来源 | 授权归属 | 交易 | 余额 | 交易源时间 | 余额时间 | 按需刷新 | 状态 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 合成快照 `fixtures/demo` | 无 | ✓ | ✓ | 固定值 | 固定值或 null | 恒为“无变化” | **已实现、已测** |
| 已核对快照（本人导入） | 本人 | ✓ | ✓ | 快照内给出 | 快照内给出 | 不支持（409 UNSUPPORTED） | **已实现**，等你提供第一份快照 |
| ChatGPT Finances | OpenAI 的 Plaid 客户身份 | — | — | — | — | — | 未发现复用途径 |
| Plaid Sandbox（First Platypus，dynamic 用户） | 本项目 Plaid 客户身份 | ✓ 实测：增删改、pending→posted 关联、无重复 | ✓ 实测（含 5 个贷款账户） | `last_successful_update` 实测会推进 | 实测全为 null | `/transactions/refresh` 在 Sandbox 可用 | **已实测**（2026-11-18，见 DEVLOG），webhook 投递未测 |
| Plaid 生产（Chase / BoA） | 本项目 Plaid 客户身份 | 未实测 | 未实测 | 未实测 | 预计 null | 未实测 | 需生产审批与 OAuth 注册 |

## 来源链接

- Plaid：[Transactions API](https://plaid.com/docs/api/products/transactions/) · [Transactions 概览](https://plaid.com/docs/transactions/) · [Items](https://plaid.com/docs/api/items/) · [Accounts](https://plaid.com/docs/api/accounts/) · [Billing](https://plaid.com/docs/account/billing/) · [Sandbox](https://plaid.com/docs/sandbox/) · [Pricing](https://plaid.com/pricing/)
- Finances：[TechCrunch 2026-05-15](https://techcrunch.com/2026/05/15/openai-launches-chatgpt-for-personal-finance-will-let-you-connect-bank-accounts/) · [OpenAI 帮助中心](https://help.openai.com/en/articles/20001222-finances-in-chatgpt)（抓取返回 403，未读到原文） · [OpenAI 发布页](https://openai.com/index/personal-finance-chatgpt/)（同上）
