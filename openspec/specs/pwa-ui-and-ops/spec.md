# PWA UI and Operations Specification

## Purpose
Deliver a clean, quiet, installable mobile-first PWA for Android and iOS with hover-reveal row actions, collapsed low-attention panels, deterministic cache-busting, and reproducible Docker deployment using `pass`-injected secrets.

## Requirements

### Requirement: Quiet Transaction Rows with Non-Overlapping Hover Actions
The transaction list UI SHALL keep resting rows clean and unobtrusive by hiding secondary controls (`.txn-actions`: type dropdown + `Update`, `+ Story`, `Mark as Home` / `Edit Split` / `Make Private`) until hover, focus-within, or touch `⋯` toggle. When collapsed, `.txn-actions` SHALL use `pointer-events: none` and SHALL NOT overlap transaction text.

#### Scenario: Desktop hover reveals actions without covering text
- **GIVEN** a user views the Transactions tab on desktop
- **WHEN** the user moves the pointer over a transaction row
- **THEN** `.txn-actions` smoothly expands below `.txn-top` while leaving merchant, metadata, and amount fully visible

### Requirement: Low-Attention Sections Collapsed by Default
The **Bills → My Reminder Alerts** card SHALL display only unread alerts by default and place read alert history inside a collapsed `<details>` toggle (`Show alert history (N)`). The **Sync & Settings** tab SHALL keep **Email Mailboxes (IMAP)** and **My Alert Delivery Channels** expanded while collapsing **Fallback LLM Model**, **Batch Preview**, **Paste Email Tester**, **Learned Regex Rules**, **LLM Few-Shot Examples**, **Recent Email Processing Log**, **Application Logs (Last 500 Lines)**, and **Household Members** by default.

### Requirement: Admin Application Log Viewer
The backend SHALL attach a thread-safe 500-line in-memory ring-buffer handler (`hearthledger/log_buffer.py`) to the root logger and expose `GET /api/admin/logs?limit=500&level=&q=` restricted strictly to admin users (`403` for non-admin members).

#### Scenario: Member denied access to application logs
- **GIVEN** an authenticated non-admin member requests `GET /api/admin/logs`
- **WHEN** the server checks RBAC
- **THEN** the response is HTTP `403`

### Requirement: Click-Only Month Navigation
The topbar SHALL provide previous/next month buttons (`‹` / `›`), a clickable month label opening a year + 4×3 month grid popover, and a permanently rendered `Today` button disabled when viewing the current real month so control widths never shift.

#### Scenario: Today button disabled on current month
- **GIVEN** the user navigates back to the current real month
- **WHEN** `updateMonthNav()` runs
- **THEN** the `Today` button remains visible in place with `disabled = true`

### Requirement: Android Launcher Safe Insets, Topbar Layout, and Icon
The Android wrapper (`android/`) targeting API 35 SHALL apply `WindowInsetsCompat` padding for `systemBars`, `displayCutout`, and `ime` with a `#0f6e5b` top spacer so content never clips under the front camera cutout (e.g., Galaxy S24 Ultra), inject narrow-screen CSS to stack `.topbar` into two balanced rows, and ship vector adaptive launcher icons matching `web/icon.svg`.

#### Scenario: All alerts read
- **GIVEN** a user has 20 read alerts and 0 unread alerts
- **WHEN** the user opens the Bills tab
- **THEN** the card displays `No unread alerts.` and a collapsed `Show alert history (20)` toggle, with the `Mark all read` button hidden

### Requirement: Overview Layout and Insights Hero Card
The **Overview** tab SHALL display 5 top stat cards (including a clickable **Net Portfolio** box jumping to **Insights**) and a clean 2-column chart row containing **Monthly Trend** (properly scaled grouped bars with rounded Y-axis ticks and an `All (Combined)` / `Home / Shared` / `Personal` scope selector) and **Home Spending by Category** (labeled donut chart with exact amounts and percentages, without duplicate horizontal bar rows). The **Spends & Investments per Account** summary table SHALL live on the **Accounts** tab rather than **Overview**. The **Insights** tab SHALL lead with a large, full-width **Portfolio & Net Worth** hero card (4-column KPI row on desktop, allocation bar across IN/US/MF/FD/RD, and health ticker strip).

#### Scenario: Clicking Net Portfolio box opens Insights
- **GIVEN** an authenticated user is on **Overview**
- **WHEN** the user clicks the **Net Portfolio** top stat card
- **THEN** the UI switches to the **Insights** tab showing the full-width **Portfolio & Net Worth** hero card

### Requirement: Synchronized Asset Cache-Busting
Whenever frontend files (`web/styles.css` or `web/app.js`) change, the query version `?v=N` in `web/index.html` and `CACHE_NAME` / `STATIC_ASSETS` in `web/sw.js` SHALL be incremented together so browsers and installed PWAs receive fresh assets.

#### Scenario: Service worker cleans stale cache
- **GIVEN** a client has cached `hearthledger-v17`
- **WHEN** the updated `sw.js` (`hearthledger-v18`) activates
- **THEN** older cache keys are deleted and `v=18` assets are served

### Requirement: Containerized Deployment and Secret Injection
The application SHALL run in Docker Compose mapping host `${HOST_PORT:-3005}` to container port `8080`, persisting SQLite data under `./data:/data`, setting `TZ=${TZ:-Asia/Kolkata}` with `/etc/localtime` mounted read-only (plus a Python `get_local_tz()` fallback for slim images without `tzdata`), and injecting secrets from `pass` via `secrets.env` into RAM only during `just up`, `just restart`, `just deploy`, and `just dry-run`. Before running the rest of `scripts/deploy.sh`, deployment SHALL take an online WAL-safe SQLite snapshot into `data/backups/` and retain at most `3` snapshots (`MAX_BACKUPS`), removing the oldest when exceeded.

#### Scenario: Health check on container port
- **GIVEN** the container is running via `just deploy`
- **WHEN** Docker executes the container health check against `http://127.0.0.1:8080/api/health`
- **THEN** the endpoint returns HTTP `200` with `{"ok": true, "service": "hearthledger"}`

#### Scenario: Pre-deploy backup rotates at 3 snapshots
- **GIVEN** `data/backups/` already holds 3 snapshots and `data/hearthledger.db` exists
- **WHEN** `scripts/deploy.sh` runs
- **THEN** a new consistent snapshot is created atomically before pull/tests/build/recreate, the oldest snapshot is deleted, and exactly 3 snapshots remain
