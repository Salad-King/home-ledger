# Email Ingestion Specification

## Purpose
Poll dedicated IMAP folders/labels safely and privacy-first, parse transactions and bill statements using local regex rules first with optional local NuExtract3 (or OpenRouter) LLM fallback, and log every parse decision without LLM-as-a-Judge.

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

### Requirement: LLM-First Default Extraction with Regex Fallback
When `llm_default_extractor` is enabled (default `"1"`), `llm_fallback_enabled` is enabled, and `OPENROUTER_API_KEY` is configured, the system SHALL invoke the configured extractor LLM (`NuExtract3` by default via local `llama.cpp`, or OpenRouter) first for incoming emails, and automatically fall back to enabled `regex_rules` and built-in `parser.py` patterns when the LLM errors or returns `unknown`. When `llm_default_extractor` is disabled, the system SHALL run regex-first and fall back to LLM. When the active model contains `nuextract`, the system SHALL format prompts using `# Template:` / `# Examples:` / `# Context:`, pass `chat_template_kwargs: {"enable_thinking": false}`, read `reasoning_content` fallback, and skip Python regex synthesis.

#### Scenario: NuExtract3 runs as default extractor before regex
- **GIVEN** `llm_default_extractor` is unset (defaults to `"1"`) and `OPENROUTER_MODEL` is `NuExtract3`
- **WHEN** an email matching a built-in regex pattern is processed
- **THEN** `parse_email_with_openrouter` runs first and records `parse_method = "llm"`
- **AND** if the LLM call fails or returns `unknown`, the system falls back cleanly to regex (`parse_method = "regex"` or `"learned_regex"`)

### Requirement: Generic Credit Classification vs. Income
The parser and LLM fallback SHALL classify credit emails as `category_type = "credit"` (`category = "Credit"`) by default rather than `"income"`. Only credits matching explicit income signals (`salary`, `payroll`, `dividend`, `stipend`, `pension`, `bonus`, `interest credited`, `freelance`, `wages`) SHALL default to `category_type = "income"`. Balance-delta flips from `debit` to `credit` SHALL also set `category_type = "credit"`.

#### Scenario: Refund credit does not inflate income
- **GIVEN** an email states `"Rs. 500.00 credited to your A/c XX4321 by Amazon"` with no income keywords
- **WHEN** the parser extracts the transaction
- **THEN** `direction` is `"credit"`, `category_type` is `"credit"`, and `category` is `"Credit"`

### Requirement: Consistent Full Transaction Timestamp Resolution
When resolving transaction timestamps, the system SHALL keep `txn_date`, `txn_time`, and `txn_ts` consistent from a single full timestamp source. If the email body includes an explicit clock time, both date and time derive from the body; otherwise, when falling back to `email_header` (`received_at`), `txn_date` SHALL align to the header's local calendar date alongside `txn_time`.

#### Scenario: Delayed alert sent after midnight
- **GIVEN** an email body states `"completed on 31-Dec-2026"` with no clock time and header `Date` is `2027-01-01T03:06:39+08:00` (`2027-01-01 00:36 IST`)
- **WHEN** the transaction is saved or reprocessed
- **THEN** `txn_date` is `"2027-01-01"`, `txn_time` is `"00:36"`, and `txn_ts` is `"2026-12-31T19:06:39+00:00"`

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

### Requirement: Email Template Matching with Similarity Fallback
The system SHALL normalize each email into a structural skeleton (replacing amounts, dates, times, masked accounts, refs, and URLs with placeholders) and match incoming emails by exact `template_hash` or hybrid similarity score (`>= 0.80`) to prioritize the bound `regex_rule_id`. LLM-as-a-Judge auditing and Judge-based auto-disabling of regex rules SHALL NOT be used.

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
The system SHALL store normalized few-shot LLM examples keyed by exact `sender_email` (and optional `subject_pattern`) in `llm_examples`, seeding default examples for `dbsbank@dbs.com`, `alerts@axis.bank.in`, `onlinesbicard@sbicard.com`, and `paynet@billdesk.in`. When invoking the LLM, the system SHALL inject only examples matching the email's `From` address plus the candidate account's balance/credit-limit context. Emails processed by LLM with no matching sender example SHALL be flagged `needs_review = 1` and surfaced directly in the **Transactions** tab (not the email log) for quick form-based review and optional promotion to `llm_examples`.

#### Scenario: Unknown sender LLM parse reviewed from Transactions
- **GIVEN** an incoming email arrives from a sender with no entry in `llm_examples`
- **WHEN** the LLM parses it
- **THEN** `email_logs.needs_review` is set to `1` and the linked transaction appears under `GET /api/transactions?needs_review=1`
- **AND** when the user saves via `PUT /api/transactions/{id}` (with `clear_review: true` and optional `save_as_example: true` for admins), the transaction updates, `needs_review` clears, and future emails from that sender include the saved example

### Requirement: Single-Email LLM Reprocessing
The system SHALL expose `POST /api/email-logs/{id}/reprocess` (admin-only) to re-run a stored email directly through the LLM using sender-matched few-shot examples and account balance context, updating the linked transaction in-place when present or creating a new one otherwise.

#### Scenario: Admin reprocesses a misclassified email
- **GIVEN** an email log entry exists with a linked transaction wrongly marked `credit`
- **WHEN** the admin calls `POST /api/email-logs/{id}/reprocess`
- **THEN** the email is re-parsed via LLM with matching sender examples and account balance context, and the linked transaction is updated in-place

### Requirement: Email Processing Log Search and Filtering
The system SHALL support admin-only query parameters on `GET /api/email-logs`: `q` (multi-term case-insensitive AND search across subject, sender, body preview, raw body, status, parse method, parsed JSON, detail, mailbox label/user, and owner email/name), `user_email` (exact case-insensitive match on mailbox `imap_user` or owner `email`), `mailbox_id`, `status`, `parse_method`, and `limit` (clamped to `1–200`, default `80`), returning `total_matched` alongside `logs` and overall `stats`. The **Recent Email Processing Log** UI SHALL expose a search input, user email/status/parser dropdowns, and a `Clear` button.

#### Scenario: Admin searches email logs by multiple terms
- **GIVEN** email logs exist for multiple banks and amounts
- **WHEN** the admin queries `GET /api/email-logs?q=axis%20ref999` where `ref999` appears only in `raw_body`
- **THEN** only matching rows containing both terms are returned with `total_matched` reflecting the filtered count

#### Scenario: Admin filters email logs by user email
- **GIVEN** mailboxes belong to `u1@example.com` and `u2@example.com`
- **WHEN** the admin queries `GET /api/email-logs?user_email=u1@example.com`
- **THEN** only email logs ingested from `u1@example.com` (or owned by that user email) are returned
