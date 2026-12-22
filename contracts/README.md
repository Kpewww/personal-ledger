# v1 接口与开发样例

模拟 API 只读仓库内合成数据，默认绑定 `127.0.0.1:4100`。它既不访问银行也不调用模型。已存分析和同步作业只在本次模拟进程内存在。浏览器通过开发服务器的同源代理访问 `/api/v1`。真实服务另行实现服务端鉴权；模拟模式相当于已登录的虚构用户。

## 启动与验证

从仓库根目录运行（Python 3.9+）。

```sh
python3 tools/mock_api.py
```

另一个终端可以直接读取：

```sh
curl http://127.0.0.1:4100/api/v1/dashboard
curl 'http://127.0.0.1:4100/api/v1/subscriptions?version=demo-2026-03-06-v1'
curl http://127.0.0.1:4100/api/v1/reports/demo-w-20260306-r1
```

契约校验额外需要 PyYAML 和 jsonschema。在项目虚拟环境中运行下列命令。

```sh
python3 -m pip install 'PyYAML>=6,<7' 'jsonschema[format]>=4.18,<5'
python3 tools/check_contract.py
```

默认校验会启动临时端口的模拟服务，读合成账本逐分算出期望，再用 HTTP 测试成功、版本过期、无权限、幂等、保存和删除。CC 的本地后端准备好同一套隔离测试数据后，用 `python3 tools/check_contract.py --fixture-port 8000` 原样对测。此模式会创建模拟作业并写入、删除合成问答；只适用于专门的测试实例。

## 数字与曲线

固定截止日为 2026-03-06 PT。示例银行、账户、金额、问答和报告均为合成。周区间为 2 月 28 日至 3 月 6 日，月区间为 3 月 1–6 日。

| 指标 | 样例预期 |
| --- | ---: |
| 杂货 / 餐饮 / 购物净退款 | $70.00 / $45.00 / −$5.00 |
| 饼图分母 / 分类净额 | $115.00 / $110.00 |
| 本月 Zelle 分摊 / 本月净消费 | $10.00 / $100.00 |
| 近 7 日净消费（含 2 月 28 日 $20.00） | $120.00 |
| 信用卡欠款 / 另一张卡的溢缴 | $120.00 / $20.00 |
| 已连接资产 / 负债 / 净资产 | $1,420.00 / $120.00 / $1,300.00 |
| 3 月 1–6 日逐日累计 | $40、$90、$90、$105、$105、$100 |
| 第 6 日的上月 / 1 月 / 历史平均 | $90.00 / $77.00 / $83.50 |

前端以 `spending.currentSeriesId` 和所选 `options[].seriesId` 取两条线。选项可以指向相同的月份序列。空 `seriesId` 时展示 `unavailableReason`。`sourceMonths` 给出全部参与月份，每个日序的 `sampleCount` 表示实际样本数，平均值取该日存在且符合覆盖口径的月份。历史均值的 `date` 为 null，此时提示列日序与样本月；指定月份的点有实际日期。历史范围截到本月已有日序，短月可提前结束。金额 null 为未知，数字 0 是经过覆盖验证的零。前端不得用 0 填缺测。

饼图使用分类 `netCents > 0` 的行，分母为 `pieDenominatorCents`。负数及 Zelle 与正文的差额逐项列出。分类构成的分母是该类 `netCents`。例如外卖 $15.00 占餐饮 $45.00 的 33.33%，饼图上的餐饮则占 $115.00 的 39.13%。这两个百分比各有用途。

## 自选月份（`spending.monthSeries`）

“自选月份”让用户任选两个有数据的年月对比。`spending.monthSeries` 按时间顺序列出可选年月，每项含 `month`、`seriesId`、`coverage`、`isReportMonth`：

- 历史月指向 `series` 中 id 为 `full-YYYY-MM` 的**完整自然月序列**：从 1 日到当月真实末日（闰年 2 月 29 天），日期为实际日期。某日没有覆盖时 `cumulativeCents` 为 null，之后的累计也视为未知，不补 0。1 日就没有覆盖、整月没有可用值的月份不列出。
- 报告当月 `isReportMonth: true`，指向 `currentSeriesId`，截至报告日。
- 前端规则：只要选了报告当月，两条线都截到报告日序；两个历史月各画到自然月末；共同覆盖天数只计两边都有数值的日期。
- 原同期选项（上月、1 月、历史平均、逐月）引用的截断序列保持不变；整月序列是额外追加的，旧客户端忽略即可。该字段在 schema 中可选，以兼容旧客户端和此前冻结的报告。

合成样例：2026-01（31 天，月末累计 $156.00）、2026-02（28 天，月末累计 $172.50）、2026-03（报告当月，指向 `mar`）。校验器由 `ledger.json` 逐日重算每条单月序列，并检查天数。

## 近 7 日与本年分类汇总（`categoryPeriods`）

`dashboard.categoryPeriods.week` 与 `.year` 用于首页「最大消费类别」的近七日、本年切换；本月仍用 `spending.categories`。每项含 `period`、`coverage`、`categories`、`pieDenominatorCents`、`negativeCategoryNetCents`，结构、规则和整数美分与本月相同。`coverage=partial` 只含已知部分，`unavailable` 时 `categories` 为空、金额为 null，前端显示资料不足，不补零。该字段在 schema 中可选，以兼容旧客户端和此前冻结的报告；新版本的看板总会提供。

| 合成样例 | 期间 | 正分类分母 | 主要类别 |
| --- | --- | ---: | --- |
| 近 7 日 | 2/28–3/6 | $135.00 | 杂货 $90.00（66.7%）、餐饮 $45.00、购物 −$5.00 |
| 本年 | 1/1–3/6 | $448.50 | 杂货 $165.00、餐饮 $127.50（含甜品茶饮 $8.50）、订阅 $103.00、购物 $53.00 |

近 7 日分类合计等于 `week.categoryNetCents`。`ledger.json` 已含 1–2 月历史条目，校验会由账本独立重算本年分类和每条单月历史日序列。

### 餐饮细分（餐厅 / 外卖 / 甜品茶饮）与购物细分

- 甜品茶饮**并入餐饮**，作为餐饮 `breakdown` 的一项：`餐厅`、`外卖`、`甜品茶饮`，无法判断的仍为 `渠道待核实`。甜品茶饮包括奶茶、茶饮、咖啡店、饮料、甜品、烘焙、甜甜圈、冰淇淋、零食；专门商户（Mellow Mellow、吃茶三千、喜茶）与商户名关键词为依据。外卖平台上的订单一律算外卖。餐饮与甜品混合、又没有明细的订单列为待核实，不计入。
- 迁移：规则版本 1.1.0 起不再输出 `desserts` 类别。此前冻结的报告里仍可能出现它（报告不可修改），客户端按普通类别显示即可。
- 购物 `breakdown` 的标签：`Amazon 非杂货网购`、`其他网购`、`线下购物`，渠道未知时为 `渠道待核实`。退款沿用原支出的细分，所以样例本月购物只有 `线下购物 −$5.00`。
- 构成条只在各明细都非负、且合计等于类别净额时占满 100%。标签是展示文本，不是枚举。

## 订阅手动标记（`/subscriptions/marks`，v1 新增）

- 新增 `POST /subscriptions/marks`（需要 `Idempotency-Key`）和 `DELETE /subscriptions/marks/{id}`。样例见 `examples/subscription-mark.json`，包含正例和反例。
- 标记动作：
  - `stopped`：已停。之后如果又出现扣款，这个订阅会回到列表，并在 `reviewItems` 里提示。
  - `active`：确认是订阅，或手动添加。手动添加时不给 `key`，只给 `name`，服务端会用它生成 key。
  - `ignore`：不是订阅。
- 保存或撤销后，服务端会重新发布数据。前端需要重新读取看板和订阅。
- `Subscription` 新增两个可选字段：
  - `key`：订阅的标识，标记时用它指明是哪一项。
  - `nextDueOn`：下次扣款日。`settled=false` 且 `nextDueOn` 晚于 `asOf`，表示还没到扣款日，不应显示成“未扣款”。
- `CancelledSubscription` 新增两个可选字段：`key`，以及 `lastPostedOn`（自动判定停扣时给出最后一次扣款日）。
- `Subscriptions` 新增可选字段 `reviewItems`，内容与 `needsReview` 相同，但每条带 `key`，前端可以直接在条目上标记。
- 迁移说明：
  - 新增内容都是可选字段，旧版本数据没有这些字段。前端读不到 `key` 时，直接不显示标记按钮即可。
  - `needsReview` 保留不变。
  - 已冻结的报告保持原样。

## 净资产口径与信用卡额度（v1 调整）

- `netWorthCents` 改为“已有的钱减所有还没还的钱”，计算方式是 `assetsCents − liabilitiesCents − pendingCardChargesCents`。
- 新增 `pendingCardChargesCents`：信用卡上还没正式入账、银行余额里还没算进去的消费净额。已经被入账记录取代的那笔待入账不计。
- 新增 `pendingCashChargesCents`（可选，为 0 时省略）：支票、储蓄等现金账户上的待入账支出净额，同样从净资产里扣除。`netWorthCents` 因此等于 `assetsCents − liabilitiesCents − pendingCardChargesCents − pendingCashChargesCents`。
- `comparableNetWorthChangeCents` 仍然只比较两期的余额，不含待入账，这样和上期口径一致。
- `Account` 新增可选字段 `creditLimitCents`（信用卡额度）。只有信用卡、且来源给出额度时才会出现。
- 迁移说明：
  - 旧版本数据没有 `pendingCardChargesCents`，按 0 理解。
  - 已冻结的报告保持原样。
  - 样例里的净资产从 $1,300.00 变为 $1,292.00，差额是信用卡上 $8.00 的待入账。

## 管家对话（`POST /assistant/messages`，v1 新增）

- 前端在本机保存对话。每次请求把最近的对话一起发来：最多 20 条，最后一条必须是本人说的。服务端不保存对话正文。样例见 `examples/assistant.json`，包含正例和反例。
- 管家只能通过规则改归类，有三种改法：
  - 商户类别（`merchant_category`）；
  - 转账收款人类别（`payee_category`，例如赠予）；
  - 订阅标记（`subscription_mark`）。
- 管家不能直接改金额。
- 有改动时 `actions` 非空，`version` 是重新发布后的版本，前端随后重新读取看板和订阅。
- 每人每天有消息数上限，超过返回 429。没有配置模型时返回 503 `AI_UNAVAILABLE`。
- 新增类别 id `gifts`（赠予）。`categoryId` 本来就是字符串，前端用看板给的 `label` 显示，不需要改代码。
- 迁移说明：都是新增内容，旧接口不受影响。

## 待入账的发生时间（`Issue.occurredOn` / `occurredAt`，v1 新增）

- 待入账（`kind = pending`）的提示新增两个可选字段，在银行给出时才出现：
  - `occurredOn`：消费发生的日期；
  - `occurredAt`：消费发生的时间点（带时区）。
- 其他类型的提示没有这两个字段。
- 迁移说明：旧版本数据没有这两个字段，前端读不到时直接不显示时间。

## 记账日与待入账占位（v1 调整）

- 记账日改为实际消费日：Plaid 的 `authorized_date`；没有时用入账日 `date`。看板里的逐日明细、曲线和各期间合计都按这个日期。
- 新增 `spending.pendingDays`（可选，没有时省略）：本月待入账按消费日期分组，每组给出 `date`、`totalCents` 和 `items`。只含像消费的支出，不含转账和还款，不计入任何合计。前端在月度趋势里用虚线画“含待入账”的累计，在当天明细里标“待入账”。
- 迁移说明：
  - 已冻结的报告保持原样；
  - 新发布的版本里，跨天入账的交易会移到消费当天；跨月的交易可能因此换到上个月，相关期间会出现修订。

## 本年合计与待入账类别（v1 新增）

- 看板新增可选字段 `year`：本年 1 月 1 日至报告日的合计，结构和口径与 `week`、`month` 相同，用于总览卡片显示本年个人净消费。
- `spending.pendingDays` 有两处变化：
  - 范围从“截至报告日”改为本月整月，当天的待入账也算在内；
  - 每笔新增可选字段 `categoryId`，取银行给的初判类别，可能为空。本月消费分类在“含待入账”时按这个类别把待入账加上。
- 迁移说明：都是可选字段。旧数据没有 `year` 时，前端不显示本年；`pendingDays` 里没有 `categoryId` 的待入账，归到“待入账·类别未定”。示例数据只增加了 `year`。

## 本月收入（v1 新增）

- 新增可选字段 `spending.incomeDays`：本月截至报告日已入账的收入，按入账日分组，金额为正数。
  - 收入包括工资、利息等；
  - 不含本人账户间互转、退款，也不含朋友转来的分摊 Zelle（分摊仍然只抵扣总消费）；
  - 待入账的收入不列入；
  - 不计入任何消费合计。前端在月度趋势里画一条绿色的“本月收入”累计线，并写出“收入 − 已入账消费 = 结余”。
- 示例（金额与名称均为合成数据）：

  ```json
  "incomeDays": [
    {"date": "2026-03-02", "totalCents": 300000, "items": [{"merchant": "SYN EMPLOYER PAYROLL", "amountCents": 300000}]},
    {"date": "2026-03-05", "totalCents": 125, "items": [{"merchant": "INTEREST PAYMENT", "amountCents": 125}]}
  ]
  ```

- 迁移说明：
  - 字段可选，本月没有收入时省略；
  - 旧客户端和旧冻结报告没有这个字段，前端读不到时不画收入线；
  - 示例看板没有收入，所以 `examples/dashboard.json` 不变。

## 给朋友用：邀请注册、本人设置与管理员（v1 新增）

- 新增接口（样例见 `examples/friends.json`，包含正例和反例）：
  - `POST /session/register`：凭邀请链接注册。返回 200 表示已登录；返回 202 表示朋友名额已满，已向管理员发出申请，批准后用同一组用户名和密码登录。
  - `GET /me`：当前账号的角色、是否管理员、`aiConsent`（为 null 表示首次登录，要询问）、银行上限和已用数量、待处理的申请。
  - `POST /me/settings`：修改 AI 同意。
  - `POST /me/password`：修改密码。只有邀请注册的账号能改；配置里的账号返回 409。
  - `GET /me/export`：导出 JSON。
  - `POST /me/delete`：删除自己的账本。只有朋友账号能用，需要确认文字。
  - `POST /me/requests`：申请多连一家银行。
  - 管理员专用：`/admin/invites`、`/admin/users`、`/admin/users/{id}/disable|enable`、`/admin/requests`、`/admin/requests/{id}/approve|reject`。其他账号调用一律返回 403。
- 设置和删除用 POST，不用 PUT 或带请求体的 DELETE，这样和模拟服务、契约检查保持一致。
- 模拟服务把演示用户当作管理员。请求头 `X-Demo-Scenario: member` 时，`GET /me` 返回一位朋友的视角，方便做页面。
- 迁移说明：都是新增内容，原有接口和账号行为不变；数据库迁移 0011 只新建表。

## 管理员：AI 用量百分比、银行总名额、单独设上限、重置密码（v1 新增）

- `AdminUsers` 新增以下字段，都是新增，原有字段保留：
  - 顶层：`banksTotal`（全部已连的银行数）、`bankBudget`（总名额）；
  - 每个用户：`aiTodayPercent`（今天各项用量占当日上限的最高比例）、`aiMonthPercent`（30 天总用量占总额度的比例）、`aiToday`（各项的 `used` 和 `limit`）。
- 新增接口：
  - `POST /admin/users/{id}/banks`：请求体 `{limit}`，取 0–20；
  - `POST /admin/users/{id}/reset-link`：返回一次性链接，24 小时有效；
  - `POST /session/reset`：请求体 `{code, password}`，成功后返回会话。
- 样例见 `examples/friends.json`。
- 邀请默认有效期从 7 天改为 3 天，接口不变。

## 时间、版本和错误

- 消费区间均含首尾。交易源和余额时间可以是带时区的时间点、仅日期或 null；`appLastSuccessfulReadAt` 只表示 App 最后成功取得来源数据。不得把这些时间合成一个「银行刚刚更新」。
- `GET /dashboard` 默认为已提交的最新版本。以返回的 `version` 加载订阅、提问和跨端引用。实时版本被回收时返回 409 `VERSION_EXPIRED`，客户端重新载入整组数据。报告 ID 含修订身份，可读取该冻结版本的完整内容。已保存回答始终保留当时引用的数字。
- `coverage=partial` 表示已知部分；`unavailable` 的总额为 null。某连接信息失败时展示连接状态和最后成功时间，对现存成功快照保留其原有版本。有日期而缺时间与完全未知分别呈现。
- 所有 POST 请求都带 `Idempotency-Key`。以身份、路由和幂等键区分操作，重复相同输入返回首次结果，不同输入返回 409 `IDEMPOTENCY_CONFLICT`。刷新 `demo-a` 后轮询作业，模拟结果为 `no_changes`；`demo-b` 返回 409 `UNSUPPORTED`。生产作业亦可能是 `running`、`updated` 或 `failed`。
- 401 表示需要登录，403 表示权限不足，429 表示限频或问答预算上限，503 表示来源或模型不可用。返回 `code` 和面向用户的 `message`。在模拟服务发送请求头 `X-Demo-Scenario: signed-out`、`forbidden`，或在问答端点发送 `ai-unavailable`，可重现对应状态。

## 问答闭环

1. 对 `POST /analysis/ask` 传 `question`、当前 `version` 和可选的 `reportId`。固定样例问句为「为什么分类图比本月净消费高？」。返回 `id`、答复及 `evidence`，引用账本字段和期间。生产模型按能力字段启用，模拟服务只回答该样例问题。
2. 用户选择保存时，`POST /analyses` 提交 `answerId`。ChatGPT 的受授权写入提交 `origin=chatgpt`、用户选定的问题和回答、版本、期间及证据。服务端核对身份、权限、证据与快照后返回 ID。
3. 两个前端均能读取同一条 `GET /analyses/{id}`，或列出 `GET /analyses`。App 可 `DELETE /analyses/{id}`。真实环境财务接口及已保存分析使用 `private, no-store`。

示例输入见 [ledger.json](examples/ledger.json)，图表及时间结构见 [dashboard.json](examples/dashboard.json)，订阅见 [subscriptions.json](examples/subscriptions.json)，问答含证据的结构见 [answer.json](examples/answer.json)。报告的模拟响应由固定的索引、首页、订阅和正文构成。后端应将实际报告内容持久化为不可变快照。

## 连接银行（Plaid Link，v1 新增）

只新增 `/connections/*` 三个端点，现有端点和字段的语义不变。浏览器只接触短期 link token 和一次性 public token；银行 access token 只在服务端加密保存，不出现在任何响应里。

| 步骤 | 请求 | 结果 |
| --- | --- | --- |
| 1. 新建 | `POST /connections/link-token`，body `{}` | `201` `{linkToken, expiration, mode: "create", connectionId: null, environment}` |
| 1′. 重新授权 | `POST /connections/link-token`，body `{"connectionId": "…"}`（连接 `status` 为 `reauth_required` 时显示“重新连接”） | `201`，`mode: "update"` |
| 2. 打开 Link | 前端用 `linkToken` 初始化 Plaid Link。`environment: "sandbox"` 时页面必须标注“测试环境” | Link `onSuccess` |
| 3. 完成 | 新建：`POST /connections/exchange` `{"publicToken": "…"}`；重新授权：`{"connectionId": "…"}` | `202` `{connection: {id, institution, status}, job: SyncJob}` |
| 4. 等同步 | 按现有方式轮询 `GET /sync-jobs/{job.id}` | `updated` 时整组重读看板，版本会变 |
| 撤销 | `DELETE /connections/{id}` | `204`；之后的看板版本不含该连接，已冻结报告不变 |

- 所有 POST 照常带 `Idempotency-Key`。同一键重放 `exchange` 返回首次结果；public token 只能用一次，换新键再交同一个 token 返回 `400 BAD_REQUEST`，前端应提示重新打开 Link。
- OAuth 机构（如 Chase、BoA）会离开本站再回来。前端在打开 Link 前把 `linkToken` 存进 `sessionStorage`，回到 OAuth 返回页后，用同一个 token 加 `receivedRedirectUri` 重新初始化 Link，再执行第 3 步。返回地址由服务端配置，并在 Plaid 后台登记。
- 错误：未知连接 `404`；固定快照等非银行授权连接请求重新授权 `409 UNSUPPORTED`；新建连接时该用户已连接同一机构，`exchange` 返回 `409 UNSUPPORTED`，服务端已在上游撤销这次新授权，前端应直接显示返回的 `message`，并引导用户对原连接使用“重新连接”（同一机构的第二个授权会让账户和交易被重复计算）；多余字段或 `publicToken` 与 `connectionId` 同时提交 `400`；未配置 Plaid、生产未开通或上游不可用 `503 SOURCE_UNAVAILABLE`。在模拟服务发送 `X-Demo-Scenario: link-unavailable` 可重现 503。
- 样例：[link-token.json](examples/link-token.json)、[link-result.json](examples/link-result.json)；反例：[link-errors.json](examples/link-errors.json)。`check_contract.py` 会对模拟服务（或 `--fixture-port` 指向的测试实例）逐条执行。模拟服务的 `exchange` 只接受 `public-sandbox-demo`，不会改动固定看板样例。

### 兼容与迁移

- 纯新增：旧客户端不受影响，旧服务端对新路径返回 404。前端在“连接银行”入口遇到 404 或 503 时显示“暂不能连接银行”，看板照常可用。
- 合并后，`check_contract.py` 默认对模拟服务跑 40 个响应。后端在实现这三个端点之前，`--fixture-port` 对测会在 Link 部分失败；后端实现会在 `feat/api-plaid-sandbox`（PR #3）跟进。


## 邮箱登录链接（`/session/*`，v1 新增）

首版只允许本人邮箱登录，不需要密码。

| 步骤 | 请求 | 结果 |
| --- | --- | --- |
| 1. 请求链接 | `POST /session/link {"email": "…"}` | 一律 `202 {accepted: true, expiresInSeconds: 900}`。只有服务端配置的本人邮箱会收到邮件，其他地址静默忽略，不透露账号是否存在。频繁请求返回 429 |
| 2. 打开邮件 | 链接为 `<站点>/?login_token=<令牌>` | 前端读出令牌后，立即用 `history.replaceState` 从地址栏移除该参数 |
| 3. 换取会话 | `POST /session/verify {"token": "…"}` | `200 {email, expiresAt}`，并 `Set-Cookie: finance_session=…; HttpOnly; Secure; SameSite=Lax; Path=/`。令牌一次性、15 分钟有效，失效或已用过返回 401 |
| 读取 | `GET /session` | `200 {email, expiresAt}`；未登录 401 |
| 退出 | `DELETE /session` | `204`，作废会话并清除 cookie |

- 第 3 步用 POST 而不是 GET：邮件安全扫描器会预先访问邮件里的链接，如果用 GET，令牌会在用户点开之前就被用掉。前端可以自动发起 POST（扫描器一般不执行脚本），或者显示“确认登录”按钮。
- 所有 POST 照常带 `Idempotency-Key`。其他财务接口仍然只认会话 cookie；会话过期时前端会收到 401，回到登录页即可。
- 样例和反例见 [session.json](examples/session.json)。模拟服务只接受样例令牌，并且只能用一次；`check_contract.py` 会检查 cookie 的五个安全属性，以及令牌不能重复使用。


## 用户名密码登录（`POST /session/password`，v1 新增）

邮件登录依赖发信服务，Resend 测试发件人只能发给注册 Resend 的邮箱，所以增加用户名密码登录。现有接口不变，属于向后兼容的新增。

| 请求 | 结果 |
| --- | --- |
| `POST /session/password {"username": "…", "password": "…"}`，带 `Idempotency-Key` | `200 {email, expiresAt}`，签发与 `/session/verify` 相同的 `finance_session` cookie |
| 用户名不存在或密码错误 | 一律 `401 UNAUTHENTICATED`，不透露是哪一项错了 |
| 缺字段或有多余字段 | `400 BAD_REQUEST` |
| 同一用户名或全站尝试太频繁 | `429 RATE_LIMITED` |

- 账号只在服务端配置，网站上不能注册。每个账号对应一个独立的账本：银行连接、看板、报告互不可见。
- `SessionInfo.email`：账号没有配置邮箱时返回用户名，只用于显示。
- 前端迁移：登录页改为用户名加密码表单为主，邮件登录作为备用；其余接口不变，仍然只认会话 cookie。
- 样例和反例见 [session.json](examples/session.json)。模拟服务只接受样例账号。

## 往月分类与逐笔依据（`spending.monthCategories`、`dayItems[].items[].reason`，v1 新增）

- `spending.monthCategories`：报告月之前、有覆盖的每个整月一项。结构和 `CategoryPeriod` 相同，另加 `month`（YYYY-MM）和该月的 `dayItems`，按月份升序排列。前端可以用它在“本月消费分类”里切换月份。
- `dayItems[].items[].reason`：这一笔归到这个类别的依据，例如“已入账日常支出”“模型联网识别为餐饮（把握 90%），覆盖了银行给的杂货”“按订单邮件拆分：…”。
- 两个字段都是可选新增。旧客户端可以忽略；旧的冻结报告里没有这两个字段。
- 口径变化：杂货构成改为按商家显示，不再合并成“其他已核实杂货”。

## 收据推送令牌（`/evidence/token`，v1 新增）

每个登录账号可以自己生成一个推送令牌，并拿到一份已经填好推送地址和令牌的 Google Apps Script。这份脚本把 Gmail 里的购物收据推给后端的内部接口，用于按商品拆分类别。

| 请求 | 结果 |
| --- | --- |
| `GET /evidence/token` | `200 {configured, createdAt, lastUsedAt, emails: {parsed, notOrder, failed}}`，不含令牌 |
| `POST /evidence/token {}`，带 `Idempotency-Key` | `201 {token, endpoint, script, createdAt}`。令牌只在这次响应里出现；旧令牌立即失效。响应含令牌原文，所以服务端不缓存这个响应，重复提交会再生成一次 |
| `DELETE /evidence/token` | `204`，停用；已导入的证据保留 |

- 服务端只保存令牌的 SHA-256。推送用的 `/internal/evidence/emails` 是给脚本调用的内部接口，不在前端契约里。
- 前端迁移：新增一个“收据推送”面板；其余接口不变。
- 样例见 [evidence-token.json](examples/evidence-token.json)。

## 最近 90 天逐日消费（`recentDays`，v1 新增）

看板新增可选字段 `recentDays`：截至报告日最近 90 天，每天的个人净消费，按时间从旧到新排列，最后一项是报告日。

```json
"recentDays": [
  {"date": "2026-03-05", "personalNetCents": 0, "coverage": "complete"},
  {"date": "2026-03-06", "personalNetCents": -500, "coverage": "complete"}
]
```

- 口径与 `week` 相同：只算已入账，已扣 Zelle 分摊，不含待入账。所以报告日前 7 天的 `personalNetCents` 加起来等于 `week.personalNetCents`。
- 覆盖不可用的日子，`personalNetCents` 为 `null`。
- 前端迁移：总览第一张卡由“近七日消费”改为“昨日消费”，可以切换近三日、近七日，或任选这 90 天里的某一天。字段缺失时（旧版本），退回显示 `week`。
- 读取看板时，服务端会按新逻辑重算一次（`RULES_VERSION` 1.2.3），不用等下次同步。

## 看板版本检查（`If-None-Match`，v1 新增）

- `GET /dashboard`（不带 `version`）的响应头新增 `ETag: "<版本号>"`。
- 请求带 `If-None-Match: "<版本号>"`、且最新版本没有变化时，返回 `304`，没有正文；有变化时照常返回 `200` 和整份看板。
- 用途：前端定时检查有没有新版本时，不必每次传整份看板。
- 前端迁移：可选。不带这个请求头的请求行为不变。

## 手机小组件只读令牌（`/widget/token`，v1 新增）

每个登录账号可以自己生成一个只读令牌，交给手机小组件的定时任务，让它每天读一份很小的看板摘要。

| 请求 | 结果 |
| --- | --- |
| `GET /widget/token` | `200 {configured, createdAt, lastUsedAt}`，不含令牌 |
| `POST /widget/token {}`，带 `Idempotency-Key` | `201 {token, endpoint, createdAt}`。令牌只在这次响应里出现；旧令牌立即失效。响应含令牌原文，所以服务端不缓存这个响应，重复提交会再生成一次 |
| `DELETE /widget/token` | `204`，作废 |

- 服务端只保存令牌的 SHA-256。令牌只能 `GET endpoint`（`/internal/widget/summary`，`Authorization: Bearer <令牌>`），不能登录、不能读看板、不能改任何东西。
- 摘要接口给定时任务调用，不在前端契约里；它完全从最新已发布的看板版本算出，只有金额、类别、日期和最近几笔消费的商户名，不含账户名和账号。字段见样例里的 `summary`。
- `summary.recent`（新增）：最近 8 笔消费，新到旧，每笔 `{date, merchant, amountCents, categoryId, pending}`。来源是看板里的本月待入账（按消费日）、本月逐笔明细 `dayItems`（按入账日），不够时补上个月的明细；只列花出去的钱，不列退款和收入；商户名最多 24 个字符。
- 前端迁移：账户面板新增“手机小组件”一栏；其余接口不变。
- 样例见 [widget-token.json](examples/widget-token.json)。

## 报告作业、博客式简报与可疑支付提示（v1 新增）

周报、月报按 requirements.md §6 先出 Plan，放行后才读新交易、生成草稿，验收后冻结。新增 `/report-jobs*` 四个端点；`Report` 与 `ReportIndexEntry` 只增加**可选**字段，现有字段语义不变。

| 步骤 | 请求 | 结果 |
| --- | --- | --- |
| 读作业 | `GET /report-jobs` | `200 {jobs: ReportJob[]}`，新到旧。Plan 由每日定时任务创建（周六出截至周五的 7 天，1 日出上一个完整月），不读新交易、不调模型 |
| 放行 | `POST /report-jobs/{id}/authorize`，body `{}` | `202`，`status` 为 `generating`（后台生成）或已完成的 `draft` / `check_failed`。允许从 `plan_pending`、`draft`、`check_failed`、`frozen` 放行；`generating`、`superseded` 返回 `409 INVALID_STATE` |
| 轮询 | `GET /report-jobs/{id}` | `generating` 时继续轮询；`draft` 带 `draft.{version, brief, alerts, checks}`；`check_failed` 的 `message` 说明“试跑未通过”的原因 |
| 验收 | `POST /report-jobs/{id}/approve`，body `{}` | 只接受 `draft`，`200` 返回 `status: "frozen"` 与 `reportId`。之后 `GET /reports/{reportId}` 读取冻结报告 |

- 两个 POST 照常带 `Idempotency-Key`，body 必须是空对象（多余字段 `400`）。同一期再次放行、验收会得到 `revision + 1` 的新报告 ID，旧报告内容不变。
- `superseded`：新一期的 Plan 出现时，同类型尚未放行的旧 Plan 会被取代。已存在冻结报告的期不再建 Plan。
- `plan.expectedCoverage` 只依据最新已提交版本估计；`plan.gaps` 列出放行前已知的数据缺口。

### 新报告的可选字段

- `Report.brief`：`{title, lede, sections[{slot, heading, body}], generator{kind, model}}`。`slot` 依次为 `spending`、`categories`、`subscriptions`、`watch`、`closing`，按此顺序给出、各最多一次；`spending` 必有，有提示时必有 `watch`。**正文中的金额由服务端从账本填入**：模型（`generator.kind = "model"`）只负责措辞，写出的数字或未知引用会被拒绝并改用规则稿（`"rules"`）。
- `Report.alerts`：可疑支付提示 `Alert[]`，无提示时为空数组。提示只作提醒，不改变任何金额口径。`kind`：

  | kind | 规则（默认阈值） | severity |
  | --- | --- | --- |
  | `large_charge` | 单笔 ≥ $300，或 ≥ 该商户历史中位数 3 倍（至少 3 笔历史、单笔 ≥ $20） | warn |
  | `duplicate_charge` | 同商户、同金额（≥ $10）在 3 天内出现两次 | warn |
  | `new_merchant_large` | 此前 60 天覆盖完整、从未出现的商户，单笔 ≥ $100 | info |
  | `subscription_price_change` | 约每月一次、金额固定的扣款变化 ≥ 5% | info |
  | `refund_unmatched` | 退款没有配上原支出（同待核实事项） | info |
  | `category_spike` | 类别比此前同长度、覆盖完整期间的平均高 50% 以上且多 $50；已被单笔提示解释的金额不计 | info |

- `ReportIndexEntry.title`、`alertCount`：往期列表直接显示标题和提示条数。
- 前端：有 `brief` 时显示博客式简报（标题、导语、提示框、各段落、“查看详细报告”），没有时回退到现有简报；详细报告在最前列出全部提示。warn 在前，按金额从大到小。

### 样例与兼容

- 合成样例 [report-job.json](examples/report-job.json) 由真实后端用演示数据生成：2026 年 2 月月报的 Plan、草稿、冻结作业和冻结报告（演示数据该月没有触发提示）。[alerts.json](examples/alerts.json) 含六种提示的正例，以及未知类型、缺字段、非整数美分、未知严重度和放行附带参数等反例。
- 模拟服务的放行立即返回草稿；真实服务可能先返回 `generating`。`check_contract.py` 的轮询读取不计入响应数，默认对模拟服务跑的响应数见文末。
- 迁移：旧报告没有 `brief`、`alerts`、`title`、`alertCount`，客户端必须容许缺省；旧客户端忽略这些字段即可。错误码新增 `INVALID_STATE`（`409`），未识别时按 `message` 展示。


## 只拉取同步、一键生成简报、逐日明细（v1 新增，均为可选字段或新端点）

### `POST /sync-jobs` 的 `mode`

- 新增可选字段 `mode`：`refresh`（默认，与以前相同）请银行立即更新，需要连接 `canRequestUpdate`，按次计费，服务端有每日上限（超出 `429 RATE_LIMITED`）；`pull` 只取数据源已有的最新数据，不请银行更新，所有连接都可用，固定快照直接 `no_changes`。
- 前端用法：打开看板时，对上次成功读取超过 10 分钟的已连接银行自动发一次 `pull`；结果为 `updated` 时整组重读看板。
- 请求体只接受 `connectionId` 与 `mode`，多余字段或未知 `mode` 为 `400`。
- 例：`{"connectionId": "demo-b", "mode": "pull"}` → `202`；`{"connectionId": "demo-a", "mode": "now"}` → `400`。

### `POST /report-jobs`（立即生成简报）

- 请求 `{"range": "last7" | "month_to_date"}`，带 `Idempotency-Key`。截止到昨天（PT）：`last7` 为近 7 天（`kind: weekly`），`month_to_date` 为本月 1 日至昨天（`kind: monthly`；1 日当天为上个整月）。
- 同一日期范围已有作业时复用并重新放行；点击本身就是放行，写审计。返回 `202` 与 `ReportJob`，之后照常轮询 `GET /report-jobs/{id}`、验收。
- 未知 `range` 或多余字段为 `400`。
- 标题由服务端生成，写明汇总范围与生成日期，例如“11 月 12 日（周四）到 18 日（周三）账目 · 11 月 19 日生成”；本月至今为“…账目（本月至今） · …生成”；整月为“2026 年 10 月账目 · 11 月 1 日生成”。

### `spending.dayItems`

- 本月截至报告日、每天计入分类的逐笔消费：`[{date, items: [{merchant, categoryId, amountCents}]}]`，按日期升序，只列有消费的日期，每天按金额从大到小。退款为负数。
- 恒等式：每天各项之和 = 当天分类净额（支出 + 已配对退款），`check_contract.py` 由 `ledger.json` 独立重算。
- 用途：趋势图下方显示鼠标所在（或点选）那天花在哪里。旧客户端与旧冻结报告没有该字段。

### 响应数

`check_contract.py` 默认对模拟服务跑 62 个响应（新增 pull、非法 mode、一键生成、非法 range 各 1 个）。
