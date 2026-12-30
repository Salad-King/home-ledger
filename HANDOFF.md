# HearthLedger — New Chat Handoff

> Generated: 2026-12-30  
> Repo: `/mnt/hot_storage/softwares/home-ledger`  
> Remote: `git@github.com:Salad-King/home-ledger.git` (branch `main`)  
> Last pushed commit: `e1118f3` (**note:** substantial working-tree changes are currently uncommitted — see below)

## 1. Quick Context
- **Zero-dependency Python 3.12 backend** (`hearthledger/`) + SQLite WAL (`./data/hearthledger.db`) + vanilla mobile-first PWA (`web/`).
- **Docker:** host `${HOST_PORT:-3005}` → container `8080` (host port `8080` is occupied by `gluetun`).
- **Secrets:** mapped in `secrets.env` as `ENV_VAR=pass_path`, injected into RAM by `justfile` / `scripts/deploy.sh` via `pass`. Never write raw secrets to `.env`, docs, or git.
- **Privacy stance:** User explicitly chose **100% local regex-only parsing** (`judge_enabled='0'`, `llm_fallback_enabled='0'` in live `app_settings`). **Do not re-enable LLM calls** unless asked.
- **Command policy:** User asked to run shell/docker/git commands themselves ("I'll run the commands from here on"). Do not run commands unless re-authorized.
- **Git hygiene:** **Do NOT use `git add -A`** (`.direnv` and user-managed `secrets.env` exist locally in the repo).

## 2. Live Deployment State (No Secrets)
- URL: `http://localhost:3005` (container name: `home-ledger`).
- Users:
  - `id=1`: `user1` / `User1` — Telegram alerts working (`chat_id` configured numerically; bot token in `pass`).
  - `id=2`: `user2` / `User2` — Telegram `chat_id` not yet saved.
- Mailboxes:
  - `id=3`: `user2@example.com` (folder `bank`, optional filters blank)
  - `id=5`: `user1@example.com` (folder `bank`, optional filters blank)
- Cutoff: `EMAIL_START_DATE=2026-12-01`.
- Learned regex rules: 47 active rules preserved across `reset-index`.
- Live DB backup: `data/hearthledger.db.bak` (DB owned by `root` because created inside Docker).
- Known open data note: card last-4 `4444` (Axis autopay) previously routed to `User1 Axis ••2222` — add `4444` as its own account if separate tracking is desired.

## 3. Repository & OpenSpec Map
- Formal behavioral specifications (OpenSpec `spec-driven`):
  - [openspec/config.yaml](openspec/config.yaml)
  - [openspec/specs/auth-and-privacy/spec.md](openspec/specs/auth-and-privacy/spec.md)
  - [openspec/specs/accounts-and-cards/spec.md](openspec/specs/accounts-and-cards/spec.md)
  - [openspec/specs/email-ingestion/spec.md](openspec/specs/email-ingestion/spec.md)
  - [openspec/specs/transactions-and-splits/spec.md](openspec/specs/transactions-and-splits/spec.md)
  - [openspec/specs/transfer-reconciliation/spec.md](openspec/specs/transfer-reconciliation/spec.md)
  - [openspec/specs/stories/spec.md](openspec/specs/stories/spec.md)
  - [openspec/specs/bills-and-reminders/spec.md](openspec/specs/bills-and-reminders/spec.md)
  - [openspec/specs/pwa-ui-and-ops/spec.md](openspec/specs/pwa-ui-and-ops/spec.md)
  - [openspec/specs/timeline-correlation/spec.md](openspec/specs/timeline-correlation/spec.md)
  - [openspec/specs/splits-and-notes/spec.md](openspec/specs/splits-and-notes/spec.md)
- Backend modules (`hearthledger/`):
  - `config.py` — env loading, `.secret_key` persistence, `EMAIL_START_DATE`.
  - `db.py` — SQLite WAL schema + additive `_ensure_column` migrations.
  - `auth.py` — `scrypt` hashing + HMAC session tokens.
  - `parser.py` — learned rules + built-in regexes, autopay (`AUTOPAY_RE`), pre-debit skip (`AUTOPAY_PRE_DEBIT_RE`).
  - `llm.py` — optional OpenRouter fallback (currently gated off in DB).
  - `judge.py` — Week 1 100% → Day 8+ seeded sampling (currently gated off in DB).
  - `imap_sync.py` — per-mailbox lock, `INSERT OR IGNORE`, `EMAIL_START_DATE`, `INFO` email logging, batch preview.
  - `transfers.py` — internal transfer pairing, counterparty check, `reconcile_card_payments()`.
  - `timeline.py` — local Android/iOS/Takeout Timeline JSON parser, exact/nearby/same-day correlator, saved place labels, spend-by-place summary.
  - `splits.py` — transaction splits (`equal_50_50`, `custom_pct`, `exact_amount`, `shares`), balances, settle-up lines.
  - `analytics.py` — privacy-safe dashboard, story exclusions, exact-amount splits, settlements, borrowed total, CC `payment_health`.
  - `billing.py` — total-due enforcement, bidirectional `match_all_pending_bills()`, daily reminders, 3rd/16th CC reminders.
  - `notifier.py` — ntfy / Telegram (plain text, error body logging) / webhook.
  - `scheduler.py` — background IMAP poll + daily/monthly bill reminder loops.
  - `server.py` — stdlib HTTP router & static PWA server.
  - `__main__.py` — CLI (`serve`, `seed`, `sync-now`, `check-bills`, `reset-index`).
- Frontend (`web/`): `index.html`, `app.js`, `styles.css`, `sw.js`, `manifest.json`, `icon.svg`.
  - Current cache-buster: **`?v=28`** / **`hearthledger-v28`** (**Overview** is default landing tab without embedded map; **Map** is the last tab with Full Screen toggle; Stories default to record-only with opt-in **Exclude from Totals** toggle; Splits modal uses `<Name> owes` with red/green balance colors; Transactions show date dividers + local 12-hour times with `TZ=Asia/Kolkata`).

## 4. Uncommitted Changes Pending Deploy / Commit
All implemented locally on top of `e1118f3`:
- `hearthledger/db.py`, `config.py`, `__main__.py`, `parser.py`, `llm.py`, `imap_sync.py`, `transfers.py` *(new)*, `analytics.py`, `billing.py`, `scheduler.py`, `notifier.py`, `server.py`
- `.env.example`, `tests/test_app.py` (25 tests total)
- `web/index.html`, `web/app.js`, `web/styles.css`, `web/sw.js` (now at `v=18` with collapsed alerts history and collapsed low-attention Settings cards)
- Documentation: `README.md`, `HANDOFF.md`, `openspec/`

## 5. Verification & Commands (For User to Run)
1. Validate OpenSpec docs with strict mode:
   ```bash
   openspec validate --all --strict
   ```
   *(If `openspec` CLI is not installed yet: `npm install -g @fission-ai/openspec@latest` — check https://openspec.dev)*
2. Run tests, rebuild, and deploy:
   ```bash
   just deploy
   ```
   Then hard-refresh the browser (`Ctrl + Shift + R`) to pick up `v=18`.
3. Optional maintenance:
   ```bash
   just logs
   just dry-run
   docker compose run --rm --no-deps home-ledger python -m hearthledger check-bills --force
   docker compose run --rm --no-deps home-ledger python -m hearthledger reset-index
   ```
4. When ready to commit (avoiding `git add -A`):
   ```bash
   git status
   git add hearthledger web tests openspec README.md HANDOFF.md .env.example
   git commit -m "Add transfers, stories, splits, autopay, CC health, collapsed UI, and OpenSpec docs"
   git push origin main
   ```

## 6. Pending Follow-Ups (Optional)
- Save `user2`'s numeric Telegram `chat_id` in her **Sync & Settings → My Alert Delivery Channels**.
- Add card last-4 `4444` in **Accounts** if separate Axis card tracking is wanted.
- Settle/mark paid any remaining overdue bills (e.g. `Policy Bazaar`, `Netflix`).
- Review whether earlier committed `.direnv` (`PORT=3003`) should stay ignored/untracked.
