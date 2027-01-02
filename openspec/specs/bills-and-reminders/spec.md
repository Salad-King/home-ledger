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
The system SHALL match debit transactions against pending/partial bills using matching currency, date window (`-45` to `+30` days around `due_date`), ownership compatibility, and a score threshold of `>= 3` (incorporating last-4 identifier hits only for `bill_payment` or non-source accounts paired with a biller/card-transfer cue, biller tokens with simple singular/plural normalization like `clouds`↔`cloud` ignoring corporate suffixes, `bill_payment` type, and amount match). `match_all_pending_bills()` SHALL run when bills are inserted and via `POST /api/bills/match-payments` to catch reverse-order arrivals.

#### Scenario: Autopay arrives before bill statement
- **GIVEN** a `₹10.97` debit for `Google Cloud` was already ingested before a `Google Clouds` bill for `₹10.97` is created
- **WHEN** `match_all_pending_bills()` runs
- **THEN** the payment is recorded in `bill_payments`, the bill transitions to `paid`, and a `bill_paid` confirmation alert is delivered

#### Scenario: Unrelated source-account debit never pays scheduled bill
- **GIVEN** a pending `Axis Bank Ltd.` bill has `account_identifier: "4421"` and `bill_type: "other"`
- **WHEN** ordinary `expense` debits from bank account `XX4421` (e.g. `Amazon India`, `BLINKIT`) are checked by `match_all_pending_bills()`
- **THEN** none of them match the bill and its status stays `pending` with `paid_amount = 0`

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

### Requirement: Autopay Execution Date Quiet Window and Low-Balance Surface
The system SHALL store an optional `autopay_date` on bills (extracted from upcoming autopay / scheduled auto-debit emails or set/cleared via `POST /api/bills/{id}/autopay`) and SHALL clear hallucinated `minimum_amount_due` values when the email text does not explicitly mention minimum due. Unpaid autopay bills SHALL stay hidden from the default `GET /api/bills?status=active` view and skip `bill_new` and daily reminder alerts unless `today > autopay_date + 1 day` (`autopay_overdue`) OR the linked account's known `current_balance` is strictly less than `remaining_due` (`low_balance`). Users SHALL be able to reveal hidden scheduled autopay bills via `include_autopay=1`.

#### Scenario: Scheduled autopay bill stays hidden until overdue or low balance
- **GIVEN** a pending `Google Clouds` bill for `₹17.88` has `autopay_date: "2027-01-03"` on an account with `current_balance: 500.00`
- **WHEN** `GET /api/bills?status=active` and `run_daily_bill_reminders()` run on `2027-01-04`
- **THEN** the bill is omitted with `hidden_autopay_count = 1` and no reminder alert is sent
- **AND** on `2027-01-05` (beyond 1 day after `autopay_date`) or if `current_balance` drops to `10.00`, the bill surfaces and daily reminders fire

#### Scenario: Max Limit e-mandate notice clears bogus minimum due
- **GIVEN** an LLM returns `minimum_amount_due: 17.88` for an Axis e-mandate notice that only mentions `"Max Limit: INR 17.88"`
- **WHEN** `_build_llm_bill_result()` normalizes the bill
- **THEN** `minimum_amount_due` is cleared to `null` and `autopay_date` defaults to `due_date`
