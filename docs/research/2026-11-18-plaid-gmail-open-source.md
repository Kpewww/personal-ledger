# Plaid、Gmail 与开源项目调研

调研日期为 2026-11-18。结论用于确定实现路线，不表示候选项目已经通过完整安全审计。采用第三方代码前仍需逐文件确认许可证、版本和维护状态。

## 结论

本项目继续使用自己的记账口径、OpenAPI 和验收数据。银行主数据走 Plaid 或用户确认的快照。Gmail 作为证据层，补足 Amazon、外卖、订阅、退款和模糊商户的订单明细。邮件证据不会单独新增一笔消费，也不会覆盖银行实际入账日和金额。

第一阶段先完成 Plaid Sandbox。Gmail 在银行流水稳定后接入，因为证据匹配依赖稳定的 transaction ID、金额方向、入账状态和版本。Gmail 首版使用只读授权、窄查询、手动导入和待核实队列。后续有必要再增加增量 watch。

## 候选项目

| 项目 | 调研时状态 | 可以借鉴 | 处理方式 |
| --- | --- | --- | --- |
| [Plaid Quickstart](https://github.com/plaid/quickstart) | 官方、MIT、约 769 stars | Link token、public token exchange、OAuth redirect 和各语言 SDK 的最小闭环 | 作为 Plaid 接入的权威代码参考 |
| [Actual Budget](https://github.com/actualbudget/actual) | MIT、约 30.3k stars、持续维护 | local-first 数据模型、规则、移动端银行同步状态、导入去重和大量 E2E 测试 | 借鉴交互和测试策略；其银行同步架构不同，不直接移植 |
| [Tusk Ledger](https://github.com/BradMorphsters/tuskledger) | MIT、约 4 stars、FastAPI + React + Plaid | 与本项目技术栈接近；Link/update mode、Item health、加密 token、同步与移动端状态 | 逐项对照实现。项目较新，不能因功能多就视为生产验证 |
| [Open Finance](https://github.com/DeseretSaint/open-finance) | MIT、约 4 stars、TypeScript PWA | iPhone PWA、BYO Plaid、Agent 只读默认、权限请求与审计 | 借鉴 GPT/MCP 权限设计，不采用它的账务口径 |
| [Firefly III](https://github.com/firefly-iii/firefly-iii) | AGPL-3.0、约 25.3k stars | 成熟的导入、规则、核账和自托管运维概念 | 只做产品和架构参考；若复制代码会引入 AGPL 义务 |
| [Maybe](https://github.com/maybe-finance/maybe) | AGPL-3.0、约 54.2k stars、仓库已归档 | 账户聚合、净资产和财务 UI 信息层级 | 只做 UI 研究，不作为新核心依赖 |
| [personal-finance](https://github.com/lovloothra/personal-finance) | 约 0 stars，未检测到标准许可证 | Gmail `readonly`、按 sender/subject/date 建查询、附件 SHA-256 去重、来源追溯、下载量预估 | 采用设计思想并自行实现；不复制无明确许可证的代码 |
| [Receipts](https://github.com/kylepls/receipts) | 约 3 stars，未检测到标准许可证 | 发票提取 merchant/date/total/line items，再与已存在交易匹配；Amazon shipment 的特殊处理 | 只借鉴问题拆分；必须为多包裹、拆单和退款设计歧义队列 |
| [Finitum](https://github.com/richardhapb/finitum) | MIT、约 1 star、FastAPI | 将每种邮件格式写成声明式解析模板；可只转发选定邮件，避免整箱访问 | 可用于解析器结构和隐私更强的备用接入方式 |

成熟项目最值得借鉴的是 Actual 的测试与数据演进方式，以及 Plaid Quickstart 的官方接入闭环。与我们技术栈最接近的新项目只能作为代码审查清单，不能替代官方文档和自己的回归测试。

## Plaid Link 的首个手动验收

这组步骤只用于 Sandbox。真实 Chase 和 BoA 留到 Trial/Production、隐私展示和删除连接都验收后。

1. 确认页面或应用显示 `Sandbox`，产品包含 `Transactions`。
2. 在机构列表选 `First Platypus Bank`。它是非 OAuth 的 Sandbox 测试机构，适合先验证最短闭环。
3. 基础账户用 `user_good` / `pass_good`。需要更真实的 checking、credit card 和 loan 交易时，用 `user_transactions_dynamic`，密码填任意非空测试值。
4. 首次建议把测试机构展示的 checking 和 credit card 都选上。若显示 loan 也可选，用来验证非日常负债不会被当成消费。
5. 完成 Link 后，应用应在服务端交换 public token，保存加密后的 access token 与 Item ID，再运行 `/transactions/sync`。浏览器和日志不能出现 access token。
6. 验收结果至少包括连接状态、账户种类、首次同步条数、pending/posted 映射、游标、数据时间和再次同步无重复。
7. 再用 Sandbox 工具触发一次 `SYNC_UPDATES_AVAILABLE`，重放同一 webhook，确认第二次不会新增消费。

如果当前 Link 是 Plaid Dashboard 的 Demo 或 Sandbox Studio，它适合认识流程，但不会自动把 token 交给本项目。真正的端到端验收需要从 `finance-report` 自己的后端生成 link token，再由本项目前端或临时测试页打开 Link。

## Gmail 发票证据层

### 数据边界

- 银行流水是金额、方向和实际入账日的主事实。Gmail 发票提供订单号、订单日期、商户、税费、商品明细、订阅周期、退款描述和原始证据引用。
- 邮件中的 `charged`、`order placed` 或 invoice date 不能替代银行 posted date。只有银行流水正式入账后才进入本周、本月、分类和趋势。
- 每封邮件以 Gmail message ID 去重，附件以 SHA-256 去重。解析器版本和原始来源 ID 与提取字段一起保存，重新解析产生新修订。
- 原始正文和附件默认不发送给 GPT。模型只接收回答所需的结构化字段；需要解析复杂发票时单独显示将发送的范围。

### 匹配流程

1. 用明确 sender、subject、日期范围和 `has:attachment` 等条件寻找候选邮件，排除 spam 和 trash。
2. 提取 merchant、order ID、invoice total、tax、discount、currency、order/shipment/refund date 与 line items。保留解析置信度和证据定位。
3. 先按明确的订单号或支付引用匹配。没有共同 ID 时，使用金额、标准化商户、日期窗口和账户线索生成候选分数。
4. 唯一高置信度候选可以自动关联为 evidence。金额相同的多笔交易、拆单、多包裹、部分退款、礼品卡或多支付方式一律进待核实。
5. 证据关联只丰富已有交易。需要把 Amazon 商品细分成 grocery/shopping 时，按 line item 逐项分配；无法证明的部分继续归未知，不能因邮件来自 Amazon 就猜杂货。

### 首版界面

- 设置页有「连接 Gmail 发票」和「导入范围预览」，先显示预计邮件数、附件数、日期范围和将读取的发件人。
- 交易详情显示「银行记录」和「发票证据」，包括匹配依据与置信度。正文默认折叠，页面不展示 Gmail access token。
- 待核实页支持接受候选、换成另一笔、拆分 line items、标记无关和撤销。所有更正写审计记录。
- 首页只显示证据覆盖率或需要处理的数量，不新增第三张财务图。正式周报只在值得关注时说明证据带来的分类修订。

### OAuth 与更新

读取正文和附件需要 `gmail.readonly`，它属于 Google restricted scope。个人使用、开发和测试可能符合验证例外，但部署方式确定后仍要核对 OAuth consent、token 存储和 Google 的适用要求。首版不申请 send、modify 或完整邮箱写权限。

首版按用户点击执行一次窄范围同步。自动更新可从定时增量开始。Gmail push 依赖 Cloud Pub/Sub，watch 只通知邮箱发生变化，后端仍要通过 history/message API 取回具体变更；这一复杂度留到手动导入稳定之后。另一条隐私更强的路线是让用户把选中的发票转发到专用收件箱，只处理被转发内容。

## 决策与后续 PR

1. `feat/api-plaid-sandbox` 先接本项目的 Link token、public token exchange、首次 sync、webhook 和 reconnect。
2. `feat/web-foundation` 继续用冻结契约开发，增加连接状态入口，但真实 Link UI 等后端小契约 PR。
3. `contracts/gmail-evidence-v1` 定义 evidence、candidate match、review decision、source revision 和 import job。它不改变现有消费总额响应的含义。
4. `feat/api-gmail-evidence` 实现只读 OAuth、窄查询、附件去重、结构化解析和匹配队列。
5. `feat/web-evidence-review` 实现授权预览、证据详情和歧义处理。真邮箱只在用户授权的测试环境验收。

## 官方资料

- [Plaid Link](https://plaid.com/docs/link/)
- [Plaid Sandbox institutions](https://plaid.com/docs/sandbox/institutions/)
- [Plaid Sandbox test credentials](https://plaid.com/docs/sandbox/test-credentials/)
- [Gmail 搜索与过滤](https://developers.google.com/workspace/gmail/api/guides/filtering)
- [Gmail message](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/get)
- [Gmail attachment](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages.attachments/get)
- [Gmail push notifications](https://developers.google.com/workspace/gmail/api/guides/push)
- [Google restricted scope verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification)
