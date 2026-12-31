# Email Ingestion Specification

## Purpose
Poll dedicated IMAP folders/labels safely and privacy-first, parse transactions and bill statements using local regex rules first with optional gated OpenRouter LLM fallback and LLM-as-a-Judge auditing, and log every parse decision.

## Requirements

### Requirement: Privacy-First IMAP Polling with Optional Filters
The system SHALL poll configured IMAP mailboxes using a dedicated `folder`/label and password referenced via environment variable (`password_env`, injected from `pass`) or optional DB fallback. Both `subject_filter` and `body_filter` SHALL be optional so label-only mailboxes ingest all emails in the folder, and `filter_match` (`any` or `all`) applies when both are provided.

#### Scenario: Label-only mailbox with blank filters
- **GIVEN** a mailbox has `folder: "bank"`, `subject_filter: ""`, and `body_filter: ""`
- **WHEN** the mailbox is synced
- **THEN** all emails in `bank` on or after `EMAIL_START_DATE` are eligible for parsing without requiring filter keywords

### Requirement: Start Date Cutoff and Incremental Resumable Sync
The system SHALL honor `EMAIL_START_DATE` (default `2026-12-01`) via IMAP `SINCE` search and date checks, serialize concurrent syncs per mailbox with a non-blocking lock, advance `last_uid` incrementally, isolate per-email errors, and use `INSERT OR IGNORE` on `email_logs.message_id` to prevent duplicate-key crashes.

#### Scenario: Duplicate message across concurrent syncs
- **GIVEN** an email with an existing `message_id` is encountered again by a manual sync or CC'd inbox
- **WHEN** the system logs the email
- **THEN** `INSERT OR IGNORE` skips duplicate insertion cleanly without raising a `UNIQUE constraint failed` error

#### Scenario: Reset indexing while retaining learned rules
- **GIVEN** the operator runs `python3 -m hearthledger reset-index`
- **WHEN** the command completes
- **THEN** `transactions`, `bills`, `alerts`, `bill_payments`, and `email_logs` are cleared, `last_uid` resets to `0`, and `users`, `accounts`, `mailboxes`, `regex_rules`, and `openrouter_model` are preserved

### Requirement: Regex-First Parsing with Gated LLM Fallback
The system SHALL evaluate emails in order: (1) enabled learned `regex_rules`, (2) built-in regex patterns in `parser.py`, and (3) OpenRouter LLM fallback only when `llm_fallback_enabled` is enabled and `OPENROUTER_API_KEY` is configured. The system SHALL store the configured OpenRouter model in `app_settings` (`openrouter_model`) so updates via `POST /api/settings/llm` apply immediately without restarting the server.

#### Scenario: LLM fallback disabled for local regex-only mode
- **GIVEN** `app_settings.llm_fallback_enabled` is set to `'0'`
- **WHEN** a finance email does not match any learned or built-in regex
- **THEN** no external OpenRouter API request is made and the email is logged without sending email contents externally

### Requirement: Autopay Detection and Pre-Debit Notice Filtering
The system SHALL tag completed auto-pay / e-mandate / standing-instruction debit emails with `[Autopay]` (when not already stated in the description) and SHALL skip upcoming pre-debit notifications (e.g. `"will be debited from"`) so they are not recorded as completed transactions.

#### Scenario: Upcoming pre-debit mandate alert
- **GIVEN** an email states an amount `"will be debited from"` the user's card in the future
- **WHEN** the parser processes the email
- **THEN** it does not classify the email as a `transaction`

#### Scenario: Processed e-mandate autopay email
- **GIVEN** an email confirms `"Auto Pay for e-mandate of INR 250.00 for CLOUDSVC has been processed"`
- **WHEN** the parser processes the email
- **THEN** it records a debit transaction and triggers bill matching against pending bills

### Requirement: LLM-as-a-Judge Lifecycle and Self-Healing Templates
When `judge_enabled` is `'1'`, the system SHALL audit 100% of regex-parsed emails for the first 30 days (`month1_all`, configurable via `judge_full_days`), then switch to deterministic seeded daily sampling (`judge_daily_sample_limit`). On Judge `fail`, the system SHALL relaunch LLM extraction, synthesize and verify a replacement regex rule (up to 2 attempts), and bind it to the email's normalized template fingerprint (`email_templates`).

#### Scenario: Month 1 transitions to daily sampling
- **GIVEN** `judge_enabled` is `'1'` and `judge_started_at` is 30 or more days before today
- **WHEN** `GET /api/judge/status` is requested
- **THEN** `phase` reports `"daily_sample"` with the configured `daily_sample_limit` and `random_seed`

### Requirement: Email Template Matching with Similarity Fallback
The system SHALL normalize each email into a structural skeleton (replacing amounts, dates, times, masked accounts, refs, and URLs with placeholders) and match incoming emails by exact `template_hash` or hybrid similarity score (`>= 0.80`) to prioritize the bound `regex_rule_id`. Templates SHALL promote to `finalized` after 3 consecutive Judge passes with zero failures.

#### Scenario: Similar bank alert picks the bound regex rule
- **GIVEN** a template is stored with a verified `regex_rule_id` for an Axis Bank debit alert
- **WHEN** a new debit alert with different amount, date, and reference arrives (exact hash or similarity >= `0.80`)
- **THEN** the ingestion pipeline prioritizes that template's bound `regex_rule_id` first

### Requirement: Read-Only Batch Preview and Dry-Run Token Estimation
The system SHALL provide `POST /api/mailboxes/preview` to inspect 1–20 matching emails (including raw body previews and parse results) without writing transactions, and `scripts/dry_run_estimate.py` (`just dry-run`) to estimate regex coverage and potential LLM token cost without modifying the DB.

#### Scenario: Operator runs dry-run estimator
- **GIVEN** IMAP mailboxes are configured and credentials are injected via `pass`
- **WHEN** the operator runs `just dry-run`
- **THEN** the script fetches emails read-only using regex-only parsing and prints estimated LLM fallback token usage without mutating SQLite

### Requirement: Sender-Matched Few-Shot Examples and Review Flagging
The system SHALL store normalized few-shot LLM examples keyed by exact `sender_email` (and optional `subject_pattern`) in `llm_examples`, seeding default examples for `dbsbank@dbs.com`, `alerts@axis.bank.in`, `onlinesbicard@sbicard.com`, and `paynet@billdesk.in`. When invoking the LLM or Judge, the system SHALL inject only examples matching the email's `From` address plus the candidate account's balance/credit-limit context. Emails processed by LLM with no matching sender example SHALL be flagged `needs_review = 1` for admin review and optional promotion to `llm_examples`.

#### Scenario: Unknown sender LLM parse flagged for review and promoted
- **GIVEN** an incoming email arrives from a sender with no entry in `llm_examples`
- **WHEN** the LLM parses it
- **THEN** `email_logs.needs_review` is set to `1`
- **AND** when an admin submits `POST /api/email-logs/{id}/review` with corrected JSON and `save_as_example: true`, the linked transaction is updated, `needs_review` clears, and future emails from that sender include the saved example

### Requirement: Single-Email LLM Reprocessing
The system SHALL expose `POST /api/email-logs/{id}/reprocess` (admin-only) to re-run a stored email directly through the LLM using sender-matched few-shot examples and account balance context, updating the linked transaction in-place when present or creating a new one otherwise.

#### Scenario: Admin reprocesses a misclassified email
- **GIVEN** an email log entry exists with a linked transaction wrongly marked `credit`
- **WHEN** the admin calls `POST /api/email-logs/{id}/reprocess`
- **THEN** the email is re-parsed via LLM with matching sender examples and account balance context, and the linked transaction is updated in-place
