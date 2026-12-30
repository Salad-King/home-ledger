# Bills and Reminders Specification

## Purpose
Track bills strictly against the total amount due (never minimum due), fire targeted daily reminders until cleared or silenced, auto-match incoming payments including reverse-order arrivals, and send monthly credit card settlement reminders on the 3rd and 16th.

## Requirements

### Requirement: Total Amount Due Enforcement
The system SHALL store `total_amount_due` separately from `minimum_amount_due` (display-only) and SHALL mark a bill `paid` only when cumulative `bill_payments` reach `total_amount_due - 1.0`. Paying less than the total due (such as the minimum due) SHALL mark the bill `partial` and keep daily reminders active.

#### Scenario: Minimum due payment keeps reminders active
- **GIVEN** a bill has `total_amount_due: 20000` and `minimum_amount_due: 1000`
- **WHEN** a `₹1,000` payment is matched or recorded
- **THEN** the bill status becomes `partial`, `paid_amount` is `1000`, and daily reminders continue firing for the remaining `₹19,000`

### Requirement: Targeted Daily Reminders and Silence Controls
The system SHALL send at most one automated daily reminder per unpaid or partial bill per day (`last_alerted_date`) strictly to `assigned_to_user_id` once `hour >= DAILY_ALERT_HOUR` (default `9`). Users SHALL be able to snooze (`1d`, `3d`, `7d`, custom date), silence (`forever`), unsilence, reassign, or mark a bill paid.

#### Scenario: Snoozed or silenced bill skipped
- **GIVEN** a pending bill has `silenced_until = 'forever'` or a future ISO date
- **WHEN** `run_daily_bill_reminders()` runs with `force=False`
- **THEN** no reminder alert is created for that bill

### Requirement: Bidirectional Auto-Matching of Bill Payments
The system SHALL match debit transactions against pending/partial bills using matching currency, date window (`-45` to `+30` days around `due_date`), ownership compatibility, and a score threshold of `>= 3` (incorporating last-4 identifier hits, biller tokens with simple singular/plural normalization like `clouds`↔`cloud`, `bill_payment` type, and amount match). `match_all_pending_bills()` SHALL run when bills are inserted and via `POST /api/bills/match-payments` to catch reverse-order arrivals.

#### Scenario: Autopay arrives before bill statement
- **GIVEN** a `₹10.97` debit for `Google Cloud` was already ingested before a `Google Clouds` bill for `₹10.97` is created
- **WHEN** `match_all_pending_bills()` runs
- **THEN** the payment is recorded in `bill_payments`, the bill transitions to `paid`, and a `bill_paid` confirmation alert is delivered

### Requirement: Monthly Credit Card Settlement Reminders
The system SHALL trigger `run_monthly_cc_settlement_reminders()` on days `3` and `16` of every month (once per user per scheduled day, listing only that user's own credit cards and joint cards, plus unpaid credit card bills visible to that user).

#### Scenario: Scheduled 3rd or 16th reminder
- **GIVEN** today is the 3rd or 16th of the month and `hour >= DAILY_ALERT_HOUR`
- **WHEN** the bill scheduler or `check-bills` runs
- **THEN** each user with visible credit cards or unpaid credit card bills receives a single `cc_settlement` alert without exposing their partner's private cards

### Requirement: Push Alert Delivery and Diagnostic Logging
The system SHALL deliver alerts via configured `ntfy.sh` topic, Telegram Bot API (`TELEGRAM_BOT_TOKEN` + numeric `telegram_chat_id` sent as plain text without Markdown parsing), and/or webhook URL, recording `delivery_status` (`sent`, `failed`, or `in_app`) and logging structured `INFO`/`WARNING` lines including exact HTTP error bodies on failure.

#### Scenario: Telegram API error logged clearly
- **GIVEN** a user has an invalid `telegram_chat_id`
- **WHEN** alert delivery runs
- **THEN** the system logs the Telegram HTTP status and error body at `WARNING` level, saves the alert with `delivery_status = 'failed'`, and keeps the in-app alert visible
