# HearthLedger — Project Overview & Operations Guide

## 1. Quick Context
- **Zero-dependency Python 3.12 backend** (`hearthledger/`) + SQLite WAL (`./data/hearthledger.db`) + vanilla mobile-first PWA (`web/`).
- **Docker:** host `${HOST_PORT:-3005}` → container `8080`.
- **Timezone:** `TZ=${TZ:-Asia/Kolkata}` with `/etc/localtime` mounted read-only (plus `get_local_tz()` fallback for slim containers without `tzdata`).
- **Secrets:** copy `secrets.env.example` to `secrets.env` (gitignored) mapping `ENV_VAR=pass_path`, injected into RAM by `justfile` / `scripts/deploy.sh` via `pass`. Never commit raw secrets or local env files.
- **LLM setup:** Local `llama.cpp` in `docker-compose.yml` (`restart: unless-stopped`, `--sleep-idle-seconds 300`, RTX 3060 Ti CUDA). Both `llm_fallback_enabled` and `judge_enabled` default to enabled (`'1'`). No OpenRouter API key required (`OPENROUTER_BASE_URL=http://llama-cpp:8080/v1`, `OPENROUTER_MODEL=local-qwen`).

## 2. Repository & OpenSpec Map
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
  - `parser.py` — learned rules + built-in regexes, `parse_time()`, autopay (`AUTOPAY_RE`), pre-debit skip (`AUTOPAY_PRE_DEBIT_RE`).
  - `llm.py` — optional OpenRouter fallback (gated off when disabled).
  - `judge.py` — Week 1 100% → Day 8+ seeded sampling (gated off when disabled).
  - `imap_sync.py` — per-mailbox lock, `INSERT OR IGNORE`, `EMAIL_START_DATE`, `INFO` email logging, batch preview.
  - `transfers.py` — internal transfer pairing, counterparty check, `reconcile_card_payments()`.
  - `timeline.py` — local Android/iOS/Takeout Timeline JSON parser, `get_local_tz()`, exact/nearby/same-day correlator, saved place labels, map pins & spend-by-place summary.
  - `splits.py` — transaction splits (`equal_50_50`, `custom_pct`, `exact_amount`, `shares`), balances, per-row impact, settle-up lines.
  - `analytics.py` — privacy-safe dashboard, opt-in story exclusions, exact-amount splits, settlements, borrowed total, CC `payment_health`.
  - `billing.py` — total-due enforcement, bidirectional `match_all_pending_bills()`, daily reminders, 3rd/16th CC reminders.
  - `notifier.py` — ntfy / Telegram (plain text, error body logging) / webhook.
  - `scheduler.py` — background IMAP poll (5m) + daily/monthly bill reminder loops (30m).
  - `server.py` — stdlib HTTP router & static PWA server.
  - `__main__.py` — CLI (`serve`, `seed`, `sync-now`, `check-bills`, `reset-index`, `import-timeline`).
- Frontend (`web/`): `index.html`, `app.js`, `styles.css`, `sw.js`, `manifest.json`, `icon.svg`.
  - Current cache-buster: **`?v=32`** / **`hearthledger-v32`**.

## 3. Common Commands
```bash
just deploy                                 # test, load pass secrets, build & redeploy
just logs                                   # tail container logs
just dry-run                                # read-only regex coverage & token estimate
python3 -m unittest discover -s tests -v    # run test suite (25 tests)
openspec validate --all --strict            # validate OpenSpec docs under openspec/
docker compose run --rm --no-deps home-ledger python -m hearthledger check-bills --force
docker compose run --rm --no-deps home-ledger python -m hearthledger import-timeline --user <username> --file /data/Timeline.json
```
