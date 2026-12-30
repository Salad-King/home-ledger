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
The **Bills → My Reminder Alerts** card SHALL display only unread alerts by default and place read alert history inside a collapsed `<details>` toggle (`Show alert history (N)`). The **Sync & Settings** tab SHALL keep **Email Mailboxes (IMAP)** and **My Alert Delivery Channels** expanded while collapsing **OpenRouter Fallback Model**, **Batch Preview**, **Paste Email Tester**, **LLM-as-a-Judge & Learned Regex Rules**, **Recent Email Ingestion Log**, and **Household Members** by default.

#### Scenario: All alerts read
- **GIVEN** a user has 20 read alerts and 0 unread alerts
- **WHEN** the user opens the Bills tab
- **THEN** the card displays `No unread alerts.` and a collapsed `Show alert history (20)` toggle, with the `Mark all read` button hidden

### Requirement: Synchronized Asset Cache-Busting
Whenever frontend files (`web/styles.css` or `web/app.js`) change, the query version `?v=N` in `web/index.html` and `CACHE_NAME` / `STATIC_ASSETS` in `web/sw.js` SHALL be incremented together so browsers and installed PWAs receive fresh assets.

#### Scenario: Service worker cleans stale cache
- **GIVEN** a client has cached `hearthledger-v17`
- **WHEN** the updated `sw.js` (`hearthledger-v18`) activates
- **THEN** older cache keys are deleted and `v=18` assets are served

### Requirement: Containerized Deployment and Secret Injection
The application SHALL run in Docker Compose mapping host `${HOST_PORT:-3005}` to container port `8080`, persisting SQLite data under `./data:/data`, setting `TZ=${TZ:-Asia/Kolkata}` with `/etc/localtime` mounted read-only (plus a Python `get_local_tz()` fallback for slim images without `tzdata`), and injecting secrets from `pass` via `secrets.env` into RAM only during `just up`, `just restart`, `just deploy`, and `just dry-run`.

#### Scenario: Health check on container port
- **GIVEN** the container is running via `just deploy`
- **WHEN** Docker executes the container health check against `http://127.0.0.1:8080/api/health`
- **THEN** the endpoint returns HTTP `200` with `{"ok": true, "service": "hearthledger"}`
