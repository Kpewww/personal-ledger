# 个人账本：自己部署的私人财务看板

[English](README.md) · **中文**

自己部署、只给自己（和家人朋友）用的财务看板。通过 [Plaid](https://plaid.com) 读取银行和信用卡交易，整理成一本可以核对的账，
在手机主屏幕和电脑上看消费、信用卡欠款、净资产和订阅。可选接入 AI：写周报 / 月报、回答关于账本的问题、把订单邮件按商品拆分类别。

**在线演示（合成数据，只读）：** _coming soon / 即将上线_

| 电脑 | 手机 |
| --- | --- |
| ![电脑看板](docs/images/desktop.png) | ![手机看板](docs/images/mobile.png) |

## 能做什么

- **银行同步**：Plaid Link + webhook；余额读 `/accounts/get` 的缓存值，不产生按次计费的余额查询。
- **可核对的账**：屏幕上每个数字都能追溯到交易和一条写明的规则。退款、待入账转正、本人账户互转、信用卡还款、分摊都单独处理；
  `finance-api reconcile` 会从头重算并检查对账恒等式。
- **看板**：昨日 / 近七日 / 本月 / 本年消费、分类、各卡欠款、净资产、订阅。
- **简报与问答（可选 AI）**：数字只来自账本，模型只负责措辞。支持 OpenAI、任何 OpenAI 兼容接口（如 DeepSeek），也可以完全不用模型（规则稿）。
- **收据邮件（可选）**：Google Apps Script 推送订单邮件，按商品拆分类别。
- **多人使用**：可以邀请朋友，每人只看到自己的账；是否把数据发给 AI 由每个人自己决定。
- **便宜**：一家人用，Vercel 加 Neon（或任意 Postgres）的免费额度基本够。

## 三步跑起来（不需要任何账号或密钥）

先装 [uv](https://docs.astral.sh/uv/) 和 [Node.js 22+](https://nodejs.org)。

```bash
git clone https://github.com/Kpewww/personal-ledger.git
```

```bash
cd personal-ledger
```

```bash
./scripts/demo.sh
```

打开 http://127.0.0.1:3000 。看到的都是 `apps/api/fixtures/demo/snapshot.json` 里的合成数据。

## 让 AI 帮你装

用 Claude Code、Codex、Cursor 之类的工具打开仓库，把下面这段贴进去：

```text
先读 AGENTS.md 和 README.zh-CN.md。帮我在本地把演示跑起来，告诉我网址。
然后按 docs/deploy.zh-CN.md 一步一步带我部署一份自己的。
任何要花钱的步骤先问我；不要打印或提交我的任何密钥。
```

[AGENTS.md](AGENTS.md) 告诉 AI 仓库结构、怎么测试，以及隐私规则。

## 部署自己的一份

见 [docs/deploy.zh-CN.md](docs/deploy.zh-CN.md)：两个 Vercel 项目（`apps/api`、`apps/web`）、一个 Postgres 数据库、
一个 Plaid 账号（先用 Sandbox），以及可选的 AI 密钥。全部配置项见 [apps/api/.env.example](apps/api/.env.example)。

## 目录

| 路径 | 内容 |
| --- | --- |
| `apps/api/` | FastAPI 后端：Plaid 同步、记账引擎、简报、登录（[说明](apps/api/README.md)） |
| `apps/web/` | Next.js PWA 前端（[说明](apps/web/README.md)） |
| `contracts/` | 前后端共用的 OpenAPI 契约和样例（[说明](contracts/README.md)） |
| `requirements.md` | 记账引擎实现的产品与统计规则 |
| `tools/` | 契约检查、模拟 API、Gmail Apps Script |

## 开发

```bash
uv run --project apps/api pytest -q -o addopts="" apps/api/tests
```

```bash
uv run --project apps/api python tools/check_contract.py
```

见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 隐私

数据只存在你自己的数据库里；Plaid 令牌加密保存。仓库里只能有合成数据：不要提交真实交易、邮件、账号或密钥。

## 许可证

[MIT](LICENSE)
