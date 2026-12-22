# Instructions for AI coding assistants / 给 AI 编程助手的说明

Read this file first, then `README.md` (or `README.zh-CN.md`), `requirements.md`, and the README of the app you touch.
Reply to the user in the language they write in.

## Layout

- `apps/api/` — Python 3.12+, FastAPI, SQLAlchemy, Alembic. Managed with `uv`. Owns all accounting logic.
- `apps/web/` — Next.js + TypeScript PWA. Talks to the API only through `/api/v1` (proxied by `next.config.mjs`).
- `contracts/openapi.yaml` — the HTTP contract. Change it in its own small PR with examples.
- `requirements.md` — the accounting rules. The ledger engine (`apps/api/src/finance_api/ledger/`) implements them.

## Run and test

- Local demo, no keys: `./scripts/demo.sh` → http://127.0.0.1:3000
- Backend tests: `uv run --project apps/api pytest -q -o addopts="" apps/api/tests`
- Contract check: `uv run --project apps/api python tools/check_contract.py`
- Front end: `cd apps/web && npm ci && npx tsc --noEmit && npm run build`
- Re-derive and audit the demo ledger: `uv run --project apps/api finance-api reconcile`

Run the relevant tests before saying something works, and report the actual result.

## Helping a user deploy

Follow `docs/deploy.md` (English) or `docs/deploy.zh-CN.md` (中文) step by step.

- Ask before any step that costs money (Plaid Production, paid database plans, AI usage, domains).
- Steps that need the user's own login (Plaid, Vercel, Neon, Google) are theirs to click; explain exactly where.
- Start with Plaid **Sandbox** and the demo data; move to Production only when the user asks.
- Secrets go only into the hosting platform's environment variables (mark them Sensitive) or an untracked `.env`.

## Privacy rules (hard)

- Never put real transactions, balances, account or card numbers, email contents, names of real people,
  tokens, passwords or API keys into Git, issues, PRs, logs, test fixtures or screenshots.
- Test data must be synthetic. Real names, payees and merchant rules belong in environment variables
  (`LEDGER_FIXED_PAYEES`, `LEDGER_MERCHANT_RULES`, `LEDGER_SELF_NAMES`, …), never in code defaults.
- Do not print secret values, even partially. Refer to them by variable name.
