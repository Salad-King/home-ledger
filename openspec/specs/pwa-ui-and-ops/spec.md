# PWA UI and Operations Specification

## Purpose
Deliver a tactile, kinetic, installable mobile-first PWA across iOS, Android, and Web built on the Mineral Paper / Nocturnal Pine design system, with expressive typography, GPU-only 60fps motion, clean secondary controls, deterministic cache-busting, and reproducible Docker deployment using `pass`-injected secrets.

## Requirements

### Requirement: Quiet Transaction Rows with Non-Overlapping Hover Actions
The transaction list UI SHALL keep resting rows clean and unobtrusive by hiding secondary controls (`.txn-actions`: type dropdown + `Update`, `+ Story`, `Mark as Home` / `Edit Split` / `Make Private`) until hover, focus-within, or touch `⋯` toggle. When collapsed, `.txn-actions` SHALL use `pointer-events: none` and SHALL NOT overlap transaction text.

#### Scenario: Desktop hover reveals actions without covering text
- **GIVEN** a user views the Transactions tab on desktop
- **WHEN** the user moves the pointer over a transaction row
- **THEN** `.txn-actions` smoothly expands below `.txn-top` while leaving merchant, metadata, and amount fully visible

### Requirement: Low-Attention Sections Collapsed by Default
The **Bills → My Reminder Alerts** card SHALL display only unread alerts by default and place read alert history inside a collapsed `<details>` toggle (`Show alert history (N)`). The **Sync & Settings** tab SHALL keep **Email Mailboxes (IMAP)** and **My Alert Delivery Channels** expanded while collapsing **Fallback LLM Model**, **Batch Preview**, **Paste Email Tester**, **Learned Regex Rules**, **LLM Few-Shot Examples**, **Recent Email Processing Log**, **Application Logs (Last 500 Lines)**, and **Household Members** by default.

#### Scenario: All alerts read
- **GIVEN** a user has 20 read alerts and 0 unread alerts
- **WHEN** the user opens the Bills tab
- **THEN** the card displays `No unread alerts.` and a collapsed `Show alert history (20)` toggle, with the `Mark all read` button hidden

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

### Requirement: Mineral Paper and Nocturnal Pine Kinetic Design System
The frontend SHALL implement the **Mineral Paper** light palette (`--bg: #F2F4F3`, `--surface: #FAFBFA`, `--accent: #0E7C66`, `--gold: #C98A00`, `--danger: #D63F2E`) and **Nocturnal Pine** dark palette (`--bg: #07100E`, `--surface: #0F1D1A`, `--accent: #2DD4A8`, `--gold: #F4C430`, `--danger: #F97066`), paired with `Bricolage Grotesque` (display/hero numerals) and `Plus Jakarta Sans` (UI/body with `tabular-nums`) loaded via `display=swap` and system fallbacks. Zero emojis SHALL be used in new UI markup or badges; custom inline SVG icons and medallions SHALL be used instead.

#### Scenario: Theme tokens adapt across light and dark modes
- **GIVEN** a user opens HomeLedger on a device configured for dark mode
- **WHEN** the stylesheet and `<meta name="theme-color">` media queries apply
- **THEN** the canvas renders Nocturnal Pine (`#07100E`), brand jade shifts to `#2DD4A8`, and the browser chrome tint updates to `#07100E`

### Requirement: Asymmetric Pulse Stage Hero and Sliding Tab Indicator
The **Overview** tab SHALL open with an asymmetric 12-column **Pulse Stage** hero (7-column shared **Home Expenses** monumental figure + delta chip + 4 clickable KPI tiles including **Net Portfolio → Insights**, paired with a 5-column **Momentum Hub** showing the SVG Level/XP ring, Daily Pulse CTA, streak chip, and 3 prioritized live quest rows), collapsing to a single column on narrow viewports. The primary navigation SHALL render a single `.tab-indicator` sliding smoothly via GPU `translate3d(x, 0, 0)` and `width`.

#### Scenario: Sliding indicator tracks active tab cleanly
- **GIVEN** the user switches from **Overview** to **Bills**
- **WHEN** `updateTabIndicator()` runs
- **THEN** `.tab-indicator` smoothly glides to match the **Bills** button offset using `translate3d` and `width` without layout shift

### Requirement: Trophy and Quests Drawer with Reduced-Motion and Opt-In Audio
Clicking the topbar Level/XP pill or **Badges** button SHALL open the **Trophy & Quests Drawer** displaying level progress, active streaks, all 14 SVG badge medallions, recent XP activity, and per-user toggles for **Motion** (`full` | `reduced`) and **Celebration Sounds** (`off` by default, `sound_enabled = 0`). Both `@media (prefers-reduced-motion: reduce)` and `:root[data-motion="reduced"]` MUST disable particle bursts, odometer scrolling, magnetic hover drift, and pulsing glows while preserving crisp state updates.

#### Scenario: Reduced motion suppresses particles and continuous animation
- **GIVEN** a user sets `motion_mode = "reduced"` in the Trophy Drawer or enables OS reduced motion
- **WHEN** they claim Daily Pulse or switch tabs
- **THEN** continuous animations and canvas confetti bursts are skipped while the updated XP and confirmation banner still render immediately

#### Scenario: Audio chimes stay off by default and guard iOS Safari
- **GIVEN** a user has `sound_enabled = false` or opens the app on iOS Safari where `navigator.vibrate` is unavailable
- **WHEN** a celebration triggers
- **THEN** no audio plays unless explicitly enabled after a user gesture, and missing `vibrate` / locked `AudioContext` APIs never throw

### Requirement: Three-Device Parity (iOS, Android, Web)
HomeLedger SHALL maintain visual and functional parity across Web, Android (PWA + API 35 WebView wrapper), and iOS (Safari + Home Screen standalone PWA) with `viewport-fit=cover`, `env(safe-area-inset-*)` padding, minimum `44px` touch targets, non-hover touch controls, `#0E7C66` brand color synced across `web/manifest.json`, `web/icon.svg`, and `android/`, and an auto-stopping full-screen `#fx-canvas` celebration overlay (`pointer-events: none`) that stops its `requestAnimationFrame` loop once particles settle.

#### Scenario: Android wrapper safe insets and brand color parity
- **GIVEN** the Android wrapper (`android/`) targeting API 35 runs on a cutout display
- **WHEN** `MainActivity` applies `WindowInsetsCompat` padding for `systemBars`, `displayCutout`, and `ime`
- **THEN** the top spacer, `themes.xml`, and `ic_launcher_background.xml` all use `#0E7C66` and no controls clip under the camera cutout

### Requirement: Android Launcher Topbar Layout and Icon
The Android wrapper (`android/`) targeting API 35 SHALL inject narrow-screen CSS to stack `.topbar` into balanced rows and ship vector adaptive launcher icons matching `web/icon.svg` in jade `#0E7C66` and sovereign gold `#F4C430`.

### Requirement: Overview Charts and Insights Hero Card
Below the **Pulse Stage** hero, **Overview** SHALL show a liquid-fill **Monthly Cashflow & Savings** bar, a 2-column chart row (**Monthly Trend** with an `All (Combined)` / `Home / Shared` / `Personal` scope selector and labeled **Home Spending by Category** donut without duplicate bar rows), heat-reactive **Monthly Budgets**, **Shared Home Challenges**, and **Home Expense Summary**. The **Spends & Investments per Account** summary table SHALL live on **Accounts**. The **Insights** tab SHALL lead with a full-width **Portfolio & Net Worth** hero card.

#### Scenario: Clicking Net Portfolio box opens Insights
- **GIVEN** an authenticated user is on **Overview**
- **WHEN** the user clicks the **Net Portfolio** KPI tile inside the Pulse Stage hero
- **THEN** the UI switches to the **Insights** tab showing the full-width **Portfolio & Net Worth** hero card

### Requirement: Synchronized Asset Cache-Busting
Whenever frontend files (`web/styles.css` or `web/app.js`) change, the query version `?v=N` in `web/index.html` and `CACHE_NAME` / `STATIC_ASSETS` in `web/sw.js` SHALL be incremented together so browsers and installed PWAs receive fresh assets.

#### Scenario: Service worker cleans stale cache
- **GIVEN** a client has cached `hearthledger-v76`
- **WHEN** the updated `sw.js` (`hearthledger-v77`) activates
- **THEN** older cache keys are deleted and `styles.css?v=55` and `app.js?v=77` assets are served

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
