# 部署自己的一份

[English](deploy.md) · **中文**

大约 30 分钟。在接真实银行（Plaid Production）或打开 AI 之前，下面全部在免费额度内。
标了 **【本人】** 的步骤要你自己登录网站操作；AI 助手可以告诉你点哪里，但替你点不了。

## 0. 准备

- GitHub 账号，并 fork 一份本仓库。
- [Vercel](https://vercel.com)（Hobby 免费）：放后端和网页。
- 一个 Postgres 数据库：[Neon](https://neon.tech) 免费版即可，任何 Postgres 14+ 都行。
- [Plaid](https://dashboard.plaid.com) 账号：Sandbox 免费，用的是假银行。

## 1. 数据库 【本人】

在 Neon 新建项目，复制连接串（`postgresql://…`）。应用会自动换成正确的驱动，第一次启动时自动建表。

## 2. 生成两个密钥

```bash
uv run --project apps/api finance-api gen-key
```

输出作为 `TOKEN_ENCRYPTION_KEY`（用来加密银行令牌）。再生成一个随机的 `CRON_SECRET`：

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

## 3. 在 Vercel 建后端项目 【本人】

New Project → 导入你的仓库 → **Root Directory 选 `apps/api`**。添加下面的环境变量（密钥类的设为 **Sensitive**）。
完整列表和注释见 [apps/api/.env.example](../apps/api/.env.example)。

| 变量 | 值 |
| --- | --- |
| `APP_ENV` | 用 Plaid Sandbox 期间填 `development`，接真实银行时改 `production` |
| `DATABASE_URL` | Neon 连接串 |
| `MIGRATE_ON_START` | `true` |
| `OWNER_USER_ID` | 给自己起个 id，比如 `me` |
| `LOGIN_ACCOUNTS` | `用户名:一个长密码:me`（用户名:密码:user_id，多个账号用 `;` 隔开） |
| `TOKEN_ENCRYPTION_KEY` | 第 2 步生成的 |
| `CRON_SECRET` | 第 2 步生成的 |
| `PLAID_ENV` | `sandbox` |
| `PLAID_CLIENT_ID`、`PLAID_SECRET` | Plaid 后台的 Sandbox 密钥 |

部署，记下网址（比如 `https://my-api.vercel.app`）。

## 4. 在 Vercel 建网页项目 【本人】

New Project → 同一个仓库 → **Root Directory 选 `apps/web`**。只要一个变量：

| 变量 | 值 |
| --- | --- |
| `FINANCE_API_ORIGIN` | 第 3 步的后端网址 |

部署，记下网址（比如 `https://my-ledger.vercel.app`）。

## 5. 把两边连起来

在**后端**项目里再加这几个变量，然后重新部署后端：

| 变量 | 值 |
| --- | --- |
| `APP_BASE_URL` | 网页网址 |
| `PLAID_REDIRECT_URI` | 网页网址，末尾加 `/` |
| `PLAID_WEBHOOK_URL` | 后端网址 + `/webhooks/plaid` |

在 Plaid 后台 **【本人】** 的 *Allowed redirect URIs* 里加上同一个返回地址。

## 6. 试一下

打开网页，用 `LOGIN_ACCOUNTS` 里的账号登录，点 **连接银行**，用 Plaid Sandbox 的测试账号（`user_good` / `pass_good`）。
一分钟内看板就会出现 Sandbox 交易。

## 7. 接真实银行（会花钱，先想好）

1. **【本人】** 在 Plaid 后台申请 *Transactions* 的 Production 权限，看清页面上显示的价格。
   美国 / 加拿大的新团队可能有少量免费的 Production 名额；否则按每个银行连接每月计费。
2. 设 `PLAID_ENV=production`、Production 的 `PLAID_SECRET`、`APP_ENV=production`，重新部署。
3. 自己的规则放环境变量，不写进代码：`LEDGER_SELF_NAMES`（转账里显示的你本人的名字）、
   `LEDGER_FIXED_PAYEES`（`房东名字=rent;…`）、`LEDGER_MERCHANT_RULES`、`LEDGER_CARD_NICKNAMES`。

## 可选功能

| 功能 | 变量 | 费用 |
| --- | --- | --- |
| AI 简报、问答、商户识别 | `OPENAI_API_KEY`（或 `DEEPSEEK_API_KEY`，或 `LLM_BASE_URL` + `LLM_API_KEY` + `LLM_MODEL`） | 按量，一般每月几美分 |
| 邮件简报 / 登录链接 | `RESEND_API_KEY`、`OWNER_EMAIL`、`MAIL_FROM`、`REPORT_AUTO_GENERATE=true` | Resend 免费额度 |
| 收据邮件按商品拆分 | 登录后在「收据推送」生成 Google Apps Script，装到自己的 Gmail | 免费 |
| 每日定时任务 | `apps/api/vercel.json` 已配好（用 `CRON_SECRET`） | 免费 |

## 省钱

- Neon 免费版有每月流量上限；一家人用通常远低于上限。
- 后端只在真正有请求时才唤醒数据库，没人用的时候几乎不花钱。
