# HearthLedger

A lightweight, **self-hosted, email-only** family expense, investment, and bill-reminder tracker for couples. Zero external Python dependencies (runs on pure Python stdlib + SQLite) and serves an installable **PWA for both Android and iOS**.

## What it does
- **Joint vs. Personal privacy:**
  - Joint account transactions are visible to both partners by default.
  - Personal account transactions stay **strictly hidden** from the other person on the server side (`404` on direct access, excluded from aggregates).
  - One-tap **"Mark as Home"** turns any personal expense into a visible **Home Expense** (100% joint-covered, 50/50 split, or custom %) and updates the **Month-End Reconciliation** card automatically when the joint account runs low.
- **Email-only ingestion (works equally for Android & iOS):**
  - Polls any IMAP mailbox (separate Gmail/Outlook inboxes or a single forwarded inbox) using a dedicated label/folder so your personal emails stay untouched.
  - Tracks **spends**, **investments/SIPs**, **income**, and **self-transfers** per account (transfers don't inflate spending totals).
  - Fast offline **regex parser** first + **OpenRouter cheap-LLM fallback** (default `google/gemini-2.0-flash-lite-001`) only when regex can't parse a finance-looking email. Token usage is logged in Sync & Settings.
- **Daily payment reminder alerts (TOTAL amount due, never minimum):**
  - Extracts `total_amount_due` and stores `minimum_amount_due` separately purely for display.
  - Paying only the minimum amount due marks the bill **Partial** and **keeps firing daily alerts** for the remaining balance.
  - Alerts go **strictly to the assigned payer** (`assigned_to_user_id`) via in-app banner/feed and optional `ntfy.sh`, Telegram Bot, or webhook push.
  - One-tap **Snooze (1d / 3d)**, **Silence**, **Unsilence**, **Mark Total Paid**, or **Reassign payer**.
  - Auto-matches incoming payment emails against pending bills and stops alerts as soon as cumulative payment clears the total due.

## Quickstart (Local Python — zero installs)
```bash
cp .env.example .env
# Optional: add OPENROUTER_API_KEY in .env for LLM fallback
python3 -m hearthledger seed        # optional: loads demo household (user1 / user2, pass: demo1234)
python3 -m hearthledger serve
```
Open `http://localhost:8080`.

## Quickstart (Docker + `just` + `pass` secrets)
Secrets live in `pass` (GPG-encrypted password store) and are mapped in [secrets.env](secrets.env) (injected into RAM — never written to disk in `.env`). Right now `secrets.env` maps `OPENROUTER_API_KEY=api/openrouter`.

```bash
cp .env.example .env          # optional non-secret config overrides
just build                    # build the Docker image
just deploy                   # run tests, load secrets via pass, rebuild & redeploy
just up                       # load secrets via pass and start container
just restart                  # recreate container with fresh secrets from pass
just down                     # stop container
just logs                     # tail container logs
```

Or run the scripts directly:
```bash
./scripts/build.sh
./scripts/deploy.sh           # flags: --pull, --skip-tests, --skip-pass
```

Plain Docker Compose (without `pass`):
```bash
docker compose up -d --build
```
Data persists in `./data/hearthledger.db`.

## Accessing on Android & iOS (Recommended: Tailscale)
1. Install [Tailscale](https://tailscale.com) on the PC hosting HearthLedger and on both phones (free for personal use).
2. Open `http://<pc-tailscale-ip>:8080` (or enable `tailscale serve` for HTTPS).
3. On **Android (Chrome):** menu → **Add to Home screen / Install app**.
4. On **iOS (Safari):** Share → **Add to Home Screen**.

## Email Filter Setup (Privacy-First)
Instead of letting the app read your whole inbox:
1. Create a Gmail label called `bank-alerts` (or a dedicated free email address).
2. Add Gmail filters matching your bank/card/broker senders → **Apply label `bank-alerts`**.
3. Enable 2-Step Verification and create a **Gmail App Password**.
4. Put the password in `pass` and map it in `secrets.env` (e.g. `IMAP_PASS_USER1=email/user1_app_password`), then in **Sync & Settings → Connect IMAP Mailbox** set `Folder/Label` to `bank-alerts` and `Password Env Var` to `IMAP_PASS_USER1`. (For a single shared inbox receiving `USER1`, `USER2`, and `JOINT` alerts, use `IMAP_PASS_JOINT` with Ownership = **Joint**—exact last-4 card matching routes each card automatically.)

## Targeted Push Alerts for Daily Bills
Each user configures **their own** push channel under **Sync & Settings → My Alert Delivery Channels**:
- **ntfy.sh** *(easiest)*: install the ntfy app on Android/iOS, subscribe to a private hard-to-guess topic name (e.g. `hearth-user1-9x3k82`), and save it in your profile.
- **Telegram**: create a bot via `@BotFather`, put `TELEGRAM_BOT_TOKEN` in `.env`, and each user saves their own `telegram_chat_id`.
- **Webhook**: paste any HTTPS endpoint (Home Assistant, Gotify, Slack, etc.).

## Useful CLI commands
```bash
python3 -m hearthledger serve
python3 -m hearthledger seed
python3 -m hearthledger sync-now
python3 -m hearthledger check-bills --force
```

## Run tests
```bash
python3 -m unittest discover -s tests -v
```
