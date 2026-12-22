# Finance Report — a private, self-hosted money dashboard

**English** · [中文](README.zh-CN.md)

A personal finance dashboard you host yourself. It pulls your bank and card transactions through
[Plaid](https://plaid.com), reconciles them into a ledger you can audit, and shows spending, credit-card balances,
net worth and subscriptions on your phone's home screen and on desktop. Optional AI writes weekly / monthly briefs,
answers questions about your ledger, and splits Amazon-style order emails into per-item categories.

**Live demo (synthetic data, read-only):** _coming soon / 即将上线_

| Desktop | Phone |
| --- | --- |
| ![Desktop dashboard](docs/images/desktop.png) | ![Phone dashboard](docs/images/mobile.png) |

> The UI is currently in Simplified Chinese. The code, API and docs are bilingual-friendly; contributions for an
> English UI are welcome.

## What it does

- **Bank sync** — Plaid Link + webhooks; balances from cached `/accounts/get` (no per-call balance fees).
- **An auditable ledger** — every number on screen traces back to transactions and a written rule. Refunds,
  pending → posted, transfers between your own accounts, card payments and split bills are handled explicitly;
  `finance-api reconcile` re-derives everything and checks the accounting identities.
- **Dashboard** — yesterday / last 7 days / month / year spend, categories, card balances, net worth, subscriptions.
- **Reports & Q&A (optional AI)** — numbers always come from the ledger; the model only writes the wording.
  Works with OpenAI, any OpenAI-compatible endpoint (DeepSeek, etc.), or no model at all (rule-based draft).
- **Receipt emails (optional)** — a Google Apps Script pushes order emails; items are split into categories.
- **Multi-user** — invite friends; each person sees only their own ledger. AI use is opt-in per person.
- **Cheap to run** — fits free tiers of Vercel + Neon/any Postgres for one household.

## Try it in 3 steps (no accounts, no keys)

You need [uv](https://docs.astral.sh/uv/) and [Node.js 22+](https://nodejs.org).

```bash
git clone https://github.com/Kpewww/personal-ledger.git
```

```bash
cd personal-ledger
```

```bash
./scripts/demo.sh
```

Open http://127.0.0.1:3000. Everything you see is synthetic data from `apps/api/fixtures/demo/snapshot.json`.

## Let an AI assistant set it up for you

Open the repo in Claude Code, Codex, Cursor or similar and paste:

```text
Read AGENTS.md and README.md. Run the local demo for me and tell me the URL.
Then walk me through deploying my own copy (docs/deploy.md) one step at a time.
Ask me before anything that costs money, and never print or commit my keys.
```

[AGENTS.md](AGENTS.md) tells the assistant how the repo is laid out, how to test, and the privacy rules.

## Deploy your own

See [docs/deploy.md](docs/deploy.md): two Vercel projects (`apps/api`, `apps/web`), one Postgres database,
a Plaid account (start in Sandbox), and optional AI keys. All settings are listed in
[apps/api/.env.example](apps/api/.env.example).

## Repository layout

| Path | What |
| --- | --- |
| `apps/api/` | FastAPI backend: Plaid sync, ledger engine, reports, auth ([README](apps/api/README.md)) |
| `apps/web/` | Next.js PWA front end ([README](apps/web/README.md)) |
| `contracts/` | OpenAPI contract and examples shared by both apps ([README](contracts/README.md)) |
| `requirements.md` | Product and accounting rules the ledger implements |
| `tools/` | Contract checker, mock API, Gmail Apps Script |

## Development

```bash
uv run --project apps/api pytest -q -o addopts="" apps/api/tests
```

```bash
uv run --project apps/api python tools/check_contract.py
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Privacy

Your data lives only in your own database. Plaid tokens are encrypted at rest. Only synthetic data belongs in this
repository — never commit real transactions, emails, account numbers or keys.

## License

[MIT](LICENSE)
