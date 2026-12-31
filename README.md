# HearthLedger

A lightweight, **self-hosted, email-only** family expense, investment, and bill-reminder tracker for couples. Zero external Python dependencies (runs on pure Python stdlib + SQLite) and serves an installable **PWA for both Android and iOS**.

## What it does
- **Joint vs. Personal privacy:**
  - Joint account transactions are visible to both partners by default.
  - Personal account transactions stay **strictly hidden** from the other person on the server side (`404` on direct access, excluded from aggregates).
  - One-tap **"Mark as Home"** turns any personal expense into a visible **Home Expense** (100% joint-covered, 50/50 split, or exact-amount / custom % split) and updates the **Month-End Reconciliation** card automatically.
- **Email-only ingestion (works equally for Android & iOS):**
  - Polls any IMAP mailbox (separate Gmail/Outlook inboxes or a single forwarded inbox) using a dedicated label/folder with optional subject/body filters and `EMAIL_START_DATE` cutoff (default `2026-12-01`).
  - Tracks **spends**, **investments/SIPs**, **income**, **bill payments**, **self-transfers**, **settlements**, **borrowed**, and **refunded** entries per account.
  - Automatically deduplicates internal transfers (`same_user`, `cross_user`, `joint`) and bank-to-card payment acknowledgments so payments are counted once.
  - Fast offline **learned + built-in regex parser** first (autopay tagged, upcoming pre-debit notices skipped), with optional **OpenRouter LLM fallback** and **LLM-as-a-Judge** (both configurable and currently disabled in live DB for 100% local regex-only privacy).
- **Transaction Stories:**
  - Group related debits and reimbursements (e.g. *"Buy TV for parents"*) with a searchable transaction linker, net-balance summary, and optional exclusion from monthly dashboard totals.
- **Daily payment reminders & credit card health:**
  - Extracts `total_amount_due` and stores `minimum_amount_due` separately purely for display.
  - Paying only the minimum due marks the bill **Partial** and **keeps firing daily alerts** until cleared.
  - Bidirectional auto-matching (`match_all_pending_bills()`), manual **`Mark Paid`** button on credit cards (required date + amount), and recurring CC settlement reminders on the **3rd and 16th** of every month.
  - Credit card payment-health coloring on Accounts & Overview (`green` ≤15d, `amber` 16–20d, `red` >20d) plus top action banner.
  - Quiet mobile-first UI with hover-reveal row actions and collapsed alert history / low-attention Settings sections by default.

## Documentation & Specs
- **[HANDOFF.md](HANDOFF.md)** — concise project state, architecture map, uncommitted changes, and commands for moving to a fresh chat.
- **[openspec/](openspec/)** — formal OpenSpec (`spec-driven`) behavioral specs across all capabilities (`openspec validate --all --strict`).

## Quickstart (Local Python — zero installs)
```bash
cp .env.example .env
# Optional: add OPENROUTER_API_KEY in .env for LLM fallback
python3 -m hearthledger seed        # optional: loads demo household (user1 / user2, pass: demo1234)
python3 -m hearthledger serve
```
Open `http://localhost:3005`.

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

## Accessing on Android & iOS (ZeroTier + Home LAN)
Your two hosts:
- **Home LAN:** `http://192.0.2.10:3005`
- **ZeroTier VPN:** `http://198.51.100.10:3005`

### Android (Auto-Routing App — recommended)
A minimal open-source Kotlin/AndroidX WebView launcher lives in [android/](android/). On launch it probes both URLs in parallel (`/api/health`) and opens whichever responds first (preferring Home LAN). Build via Docker and install over `adb`:
```bash
cd android
docker run --rm -v "$PWD":/project -w /project mingc/android-build-box:latest bash -lc '
  set -e
  if ! command -v gradle >/dev/null 2>&1; then
    curl -fsSL https://services.gradle.org/distributions/gradle-8.11.1-bin.zip -o /tmp/gradle.zip
    unzip -q /tmp/gradle.zip -d /opt
    export PATH="/opt/gradle-8.11.1/bin:$PATH"
  fi
  gradle --no-daemon assembleDebug
'
adb install -r app/build/outputs/apk/debug/app-debug.apk
```
Alternatively, open `http://192.0.2.10:3005/router.html` (or `http://198.51.100.10:3005/router.html`) — the app also performs automatic health-check failover on load if the active host is unreachable.

### iOS (No Mac / Xcode required)
Because iOS blocks HTTPS pages from probing local `http://` IPs (mixed content) and doesn't allow installing Android APKs, use either:
1. **iOS Shortcuts (one-tap Home Screen icon that auto-routes):**
   - Open **Shortcuts** → **+** → add **Get Contents of URL** → `http://192.0.2.10:3005/api/health`
   - Add **If** (`Contents of URL` *contains* `ok`) → **Open URLs** `http://192.0.2.10:3005`
   - **Otherwise** → **Open URLs** `http://198.51.100.10:3005`
   - Tap the shortcut title → **Add to Home Screen** (name it `HomeLedger`).
2. **Simplest single-URL trick:** Leave **ZeroTier One** connected on iOS — `http://198.51.100.10:3005` then works on both home Wi-Fi and mobile data, so a single Safari Home Screen shortcut works everywhere.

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
python3 -m hearthledger reset-index          # clears txns/bills/alerts/email_logs, keeps users/accounts/mailboxes/regex_rules
just dry-run                                # read-only regex coverage & token estimate against IMAP
openspec validate --all --strict            # validate OpenSpec docs under openspec/
```

## Run tests
```bash
python3 -m unittest discover -s tests -v
```
