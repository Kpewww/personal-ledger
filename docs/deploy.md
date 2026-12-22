# Deploy your own copy

**English** · [中文](deploy.zh-CN.md)

About 30 minutes. Everything below fits free tiers until you connect real banks (Plaid Production) or turn on AI.
Steps marked **(you)** need your own login; an AI assistant can explain where to click but cannot do them for you.

## 0. What you need

- A GitHub account with your own copy of this repo (fork it).
- [Vercel](https://vercel.com) (Hobby, free) — hosts the API and the web app.
- A Postgres database — [Neon](https://neon.tech) Free works. Any Postgres 14+ is fine.
- A [Plaid](https://dashboard.plaid.com) account — Sandbox is free and uses fake banks.

## 1. Database **(you)**

Create a Neon project and copy its connection string (`postgresql://…`). The app converts it to the right driver and
creates its tables on first start.

## 2. Generate two secrets

```bash
uv run --project apps/api finance-api gen-key
```

Use the output as `TOKEN_ENCRYPTION_KEY` (encrypts bank tokens). Then make a random `CRON_SECRET`:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

## 3. API project on Vercel **(you)**

New Project → import your repo → **Root Directory `apps/api`**. Add these environment variables
(mark secrets as **Sensitive**). The full list with comments is in [apps/api/.env.example](../apps/api/.env.example).

| Variable | Value |
| --- | --- |
| `APP_ENV` | `development` while you use Plaid Sandbox; `production` later |
| `DATABASE_URL` | the Neon connection string |
| `MIGRATE_ON_START` | `true` |
| `OWNER_USER_ID` | any id for yourself, e.g. `me` |
| `LOGIN_ACCOUNTS` | `yourname:a-long-password:me` (username:password:user_id; `;` between accounts) |
| `TOKEN_ENCRYPTION_KEY` | from step 2 |
| `CRON_SECRET` | from step 2 |
| `PLAID_ENV` | `sandbox` |
| `PLAID_CLIENT_ID`, `PLAID_SECRET` | from the Plaid dashboard (Sandbox keys) |

Deploy, and note the URL (e.g. `https://my-api.vercel.app`).

## 4. Web project on Vercel **(you)**

New Project → same repo → **Root Directory `apps/web`**. One variable:

| Variable | Value |
| --- | --- |
| `FINANCE_API_ORIGIN` | the API URL from step 3 |

Deploy, and note the URL (e.g. `https://my-ledger.vercel.app`).

## 5. Connect the two

Add to the **API** project, then redeploy it:

| Variable | Value |
| --- | --- |
| `APP_BASE_URL` | the web URL |
| `PLAID_REDIRECT_URI` | the web URL with a trailing `/` |
| `PLAID_WEBHOOK_URL` | the API URL + `/webhooks/plaid` |

In the Plaid dashboard **(you)**, add the same redirect URI under *Allowed redirect URIs*.

## 6. Try it

Open the web URL, sign in with `LOGIN_ACCOUNTS`, click **Connect bank**, and use Plaid's Sandbox login
(`user_good` / `pass_good`). Within a minute the dashboard fills with Sandbox transactions.

## 7. Real banks (costs money — decide first)

1. **(you)** In the Plaid dashboard, request Production access for *Transactions* and read the pricing it shows.
   New US/Canada teams may get a limited number of free Production items; otherwise it is billed per item per month.
2. Set `PLAID_ENV=production`, the Production `PLAID_SECRET`, and `APP_ENV=production`; redeploy.
3. Put your own rules in environment variables, not code: `LEDGER_SELF_NAMES` (your names as they appear on transfers),
   `LEDGER_FIXED_PAYEES` (`Landlord Name=rent;…`), `LEDGER_MERCHANT_RULES`, `LEDGER_CARD_NICKNAMES`.

## Optional extras

| Feature | Variables | Cost |
| --- | --- | --- |
| AI briefs, Q&A, merchant labels | `OPENAI_API_KEY` (or `DEEPSEEK_API_KEY`, or `LLM_BASE_URL` + `LLM_API_KEY` + `LLM_MODEL`) | pay per use, usually cents a month |
| Email briefs / login links | `RESEND_API_KEY`, `OWNER_EMAIL`, `MAIL_FROM`, `REPORT_AUTO_GENERATE=true` | Resend free tier |
| Receipt emails split by item | sign in → *Receipt push* → generate a Google Apps Script and install it in your Gmail | free |
| Daily jobs | already scheduled by `apps/api/vercel.json` (uses `CRON_SECRET`) | free |

## Keeping costs low

- Neon Free has a monthly network-transfer cap; one household normally stays well below it.
- The API only wakes the database for real requests, so an idle app costs nearly nothing.
