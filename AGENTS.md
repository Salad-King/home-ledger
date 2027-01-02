# AGENTS.md — HomeLedger / HearthLedger

Context and guardrails for coding agents resuming work in this repository.

## Project Overview
- **HomeLedger** (`hearthledger/`): Self-hosted, email-first family expense, bill, investment, and net-worth tracker for a two-person household.
- **Stack**:
  - **Backend**: Python 3 stdlib only (`ThreadingHTTPServer`, `sqlite3` WAL, `imaplib`, `urllib.request`, `scrypt` auth). **Zero external Python dependencies.**
  - **Database**: SQLite at `/data/hearthledger.db` (host `./data/hearthledger.db`, untracked).
  - **Frontend**: Vanilla HTML/CSS/JS mobile-first PWA (`web/`) with service worker cache-busting (`web/index.html` `?v=N` + `web/sw.js` `CACHE_NAME`).
  - **Local LLM**: `home-ledger-llm` (`llama.cpp` CUDA server, default `NuExtract3-Q4_K_M.gguf`, text-only, no `--mmproj`, OpenAI-compatible endpoint on port `3006`).
  - **Mobile Wrapper**: Android WebView launcher (`android/`, API 35, adaptive icon matching `web/icon.svg`, edge-to-edge safe insets).
  - **Deployment**: Docker Compose (`${HOST_PORT:-3005}:8080`) managed via `justfile` + `pass`-injected `secrets.env`.

## Repository Map
- `hearthledger/`
  - `server.py` — HTTP router, REST API, RBAC, privacy enforcement
  - `db.py` — SQLite WAL schema and `_ensure_column()` migrations
  - `config.py`, `auth.py`, `log_buffer.py` — Env config, session/password auth, admin 500-line log ring buffer
  - `imap_sync.py`, `llm.py`, `parser.py`, `rules.py`, `examples.py`, `templates.py` — Email ingestion, NuExtract3/OpenRouter extraction, regex rules, few-shot examples, template fingerprinting
  - `analytics.py`, `bookkeeping.py`, `splits.py`, `billing.py`, `transfers.py`, `timeline.py`, `notifier.py`, `scheduler.py` — Dashboard math, budgets & threshold alerts, recurring detection, CSV import/export, FX rates, FY summary, splits, bills, transfers, Google Maps Timeline correlation, alerts/cron loops
  - `indmoney.py` — Portfolio tracking (`indstocks`, `indmoney_us`, `mutual_funds`, `crypto`), one-time token API sync, LLM text paste, Yahoo Finance + MFAPI/AMFI hourly refresh, INR P&L conversion, daily snapshots
  - `deposits.py` — Fixed Deposit (FD) and Recurring Deposit (RD) CRUD and compounding valuation
  - `demo.py` — Demo household seed data
- `web/` — `index.html`, `app.js`, `styles.css`, `sw.js`, `router.html`, `manifest.json`, `icon.svg`
- `android/` — Android WebView wrapper project
- `openspec/` — Spec-driven requirements (`config.yaml` and 11 specs under `openspec/specs/`)
- `tests/test_app.py` — Unit + end-to-end API/privacy test suite (`40` tests)
- `scripts/` — `build.sh`, `deploy.sh`, `dry_run_estimate.py`

## Common Commands
- **Run tests**: `python3 -m unittest discover -s tests -v` (or `just test`)
- **Check frontend JS syntax**: `node --check web/app.js && node --check web/sw.js`
- **Deploy (tests + build + secrets + restart)**: `just deploy`
- **Container status / logs**: `just status` / `just logs`
- **Regex-only IMAP dry run (zero LLM cost, DB untouched)**: `just dry-run`
- **Reset indexed data (preserves users/accounts/mailboxes/rules/model)**: `python3 -m hearthledger reset-index`

## Non-Negotiable Rules & Privacy Constraints
1. **Never run `git add -A`**: `.direnv`, `secrets.env`, `.env`, `data/`, and `models/` live locally and must stay untracked. Stage explicit file paths only.
2. **Never commit personal data or real secrets**: Use pseudonyms (`user1`/`user2`, `user1@example.com`), dummy last-4 digits (`1111`/`2222`/`3333`), fake holdings (`AMC-SILVERETF`, `ACME FIN SERVICES LTD`), and RFC 5737 documentation IPs (`192.0.2.10`, `198.51.100.10`). Never persist or log INDmoney access tokens or raw passwords.
3. **Strict per-user privacy**: Personal accounts, unshared transactions, budgets, holdings (`portfolio_holdings`, `portfolio_daily_snapshots`), deposits (`deposits`), and timeline locations must filter by `user_id` server-side (`404` on cross-user access, excluded from aggregates).
4. **Do not re-add LLM-as-a-Judge**: Removed intentionally (`judge.py` deleted; pure regex helpers live in `rules.py`).
5. **Do not change default host port**: Keep `${HOST_PORT:-3005}:8080` in `docker-compose.yml` (host port `8080` is occupied).
6. **Always sync frontend cache versions**: On any edit to `web/styles.css` or `web/app.js`, bump `?v=N` in `web/index.html` AND update `CACHE_NAME` / `STATIC_ASSETS` in `web/sw.js` together.
7. **Keep OpenSpec in sync**: Update the relevant file(s) under `openspec/specs/` and `openspec/config.yaml` when behavior or APIs change.

## Key Domain Conventions
- **Email Extraction**:
  - `llm_default_extractor` defaults to `"1"` (LLM-first using `NuExtract3` with `# Template:` / `# Examples:` / `# Context:`, `enable_thinking: false`, skipping Python regex synthesis), with automatic fallback to `regex_rules` + `parser.py` on LLM error or `unknown`.
  - Credits default to `category_type = "credit"` (`"income"` only for salary/payroll/dividend/stipend/pension/bonus/interest/freelance/wages).
  - Debits including `UPI/P2M`, `UPI/P2A`, `IMPS`, `NEFT` to another person/merchant are `"expense"`, **not** `"self_transfer"` (`self_transfer` is only when explicitly between the user's own accounts).
  - Full timestamps stay consistent from one source (`txn_date`, `txn_time`, UTC `txn_ts` using `get_local_tz()`). Manual **New Entry** and **Edit Transaction** modals both support `txn_time` and recompute UTC `txn_ts`.
- **Bookkeeping & Analytics**:
  - Indian payroll window (`INCOME_SHIFT_DAYS = 7` in `analytics.py`): income in the last 7 days of month `M-1` counts in month `M`.
  - Trends (`GET /api/trends`) default start month is `2027-01` (overridable via `app_settings.trends_start_month`) and support `?scope=all|home|personal` without double-counting shared personal expenses (`all == home + personal`).
  - Monthly budgets return contributing `transactions[]` (expandable `<details>` in Overview) and fire deduplicated alerts at `40%`, `60%`, `80%`, and `95%` (`priority="high"` at `>= 80%`).
  - Splits and Stories keep current/future months expanded and auto-collapse past months with summary headers.
  - Overview shows 5 top stat cards (including clickable **Net Portfolio** → Insights) and 2 side-by-side charts (**Monthly Trend** + labeled **Home Spending by Category** donut without bars).
  - Accounts view segments into **Bank Accounts**, **Credit Cards**, and **Investment Accounts** (plus **Wallets & Other** when present).
- **FX, Portfolio, Crypto & Deposits**:
  - FX rates auto-refresh hourly (`open.er-api.com` + Yahoo Finance fallback with `safe="="`). Manual **Refresh FX** buttons exist in both **Insights** and **Transactions** (`POST /api/fx-rates/refresh`, admin-only).
  - Portfolio & Net Worth hero card sits full-width at the top of **Insights**, computing allocation directly from `holding.source` (`indstocks`, `indmoney_us`, `mutual_funds`, `crypto`) plus `fd` / `rd`.
  - Holdings support `PUT/DELETE /api/indmoney/holdings/{id}` (switching between MF and stock/crypto clears cached `security_id`).
  - Market price refresh uses Yahoo Finance (direct ticker, `.NS`/`.BO` search fallback handling ETF prefixes and truncated names, crypto `{SYM}-{CUR}` pairs + `CRYPTOCURRENCY` search fallback, caching resolved tickers in `security_id`) and MFAPI/AMFI (`api.mfapi.in`).
  - Crypto quantities are **never rounded** on import or display (`step="any"` in edit modal, `maximumFractionDigits: 18`).
  - All portfolio values and P&L convert to base currency (`INR`) using current `fx_rates`, and daily totals persist in `portfolio_daily_snapshots` (`GET /api/indmoney/history?days=30`) for the **Table / Graph** toggle.
  - FD/RD (`hearthledger/deposits.py`) default to `quarterly` compounding and support `monthly`, `half_yearly`, `yearly`, and `simple`.

## Current State Snapshot
- Latest pushed commit on `main` / `origin/main`: `468b0e2` (history rewritten and verified free of personal data across all 18 commits).
- Current frontend cache versions: `styles.css?v=54`, `app.js?v=76`, `CACHE_NAME = "hearthledger-v76"` (verify directly before bumping).
- Tests passing: `40/40` (`python3 -m unittest discover -s tests -v`), JS syntax verified via `node --check`.
- Note on environment: `.git` writes, Docker/ADB commands, and localhost/external network calls require running outside the default read-only/offline sandbox.
