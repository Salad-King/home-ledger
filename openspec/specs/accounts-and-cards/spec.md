# Accounts and Cards Specification

## Purpose
Allow household members to define custom names, ownership, and card last-4 identifiers for shared-inbox routing, record manual credit card payments without email notices, and monitor credit card payment health.

## Requirements

### Requirement: Custom Account and Card Naming with Ownership
The system SHALL support creating and updating accounts (`bank`, `credit_card`, `investment`, `wallet`) with custom `name`, `institution`, last-4 `identifier`, `currency`, and `owner_type` (`personal` or `joint`). Updating an account's ownership SHALL optionally propagate ownership and default `is_shared` visibility to existing transactions on that account when `apply_to_existing` is true.

#### Scenario: Rename card and assign ownership
- **GIVEN** User 1 has an auto-created account with identifier `1234`
- **WHEN** User 1 submits `PUT /api/accounts/{id}` with `name: "Card A"`, `owner_type: "joint"`, and `apply_to_existing: true`
- **THEN** the account is renamed to `Card A`, its `owner_user_id` becomes `NULL`, and its existing transactions become shared (`is_shared = 1`)

#### Scenario: Shared-inbox routing by last-4 identifier
- **GIVEN** a joint IMAP mailbox receives alerts for both personal and joint cards
- **WHEN** an incoming email contains a card last-4 matching an account's `identifier`
- **THEN** the parser routes the transaction to that specific account and inherits its `personal` or `joint` ownership

### Requirement: Manual Credit Card Mark Paid
The system SHALL expose `POST /api/accounts/{id}/mark-paid` requiring a valid `paid_date` and a positive `amount` so users can record app-based card payments that generate no email notification. The action SHALL create a manual `bill_payment` debit transaction and mark any pending or partial bills linked to that `account_id` as `paid`.

#### Scenario: Record manual card payment
- **GIVEN** User 1 owns a credit card account with a pending bill linked to it
- **WHEN** User 1 calls `POST /api/accounts/{id}/mark-paid` with `paid_date: "2026-12-30"` and `amount: 5000.00`
- **THEN** a `manual` `bill_payment` transaction is inserted for `5000.00` on `2026-12-30`, the linked pending bill transitions to `paid`, and the card's payment health updates to `green`

#### Scenario: Missing amount or date rejected
- **GIVEN** User 1 has a credit card account
- **WHEN** User 1 submits `POST /api/accounts/{id}/mark-paid` with `amount: 0` or empty `paid_date`
- **THEN** the system rejects the request with HTTP `400`

### Requirement: Credit Card Payment Health Indicators
The system SHALL compute `last_payment_date`, `days_since_payment`, and `payment_health` for every `credit_card` account using both matching payment transactions and `bill_payments.paid_date`. Cards paid within 15 days SHALL be `green`, 16–20 days SHALL be `amber`, and over 20 days SHALL be `red`. Cards with no recorded payment SHALL derive age from their earliest debit expense (`red` if over 20 days, `amber` if 0–20 days, `none` if no spends exist).

#### Scenario: Card with recent payment
- **GIVEN** a credit card has a recorded payment 10 days ago
- **WHEN** the user requests `GET /api/dashboard`
- **THEN** the account reports `payment_health: "green"` and `days_since_payment: 10`

#### Scenario: Card with spends and no recorded payment
- **GIVEN** a credit card has no payment rows and its earliest expense is 22 days ago
- **WHEN** the user requests `GET /api/dashboard`
- **THEN** the account reports `last_payment_date: null`, `days_since_payment: 22`, and `payment_health: "red"`
- **AND** the dashboard overview surfaces the card in the top `#cc-health-banner` warning

### Requirement: Per-Account Balance and Credit Limit Correlation
The system SHALL store optional `current_balance`, `credit_limit`, and `balance_updated_at` on each account, editable via `POST /api/accounts` and `PUT /api/accounts/{id}`. `PUT /api/accounts/{id}` SHALL only update `balance_updated_at` when `current_balance` actually changes so renaming an account or editing its limit does not suppress delayed email updates. When an email includes an `available_balance`, the system SHALL compare it against the account's previous balance (for chronologically newer/equal non-credit-card transactions) to correct `direction` (`debit` if decreased, `credit` if increased) and update `current_balance`.

For all transaction mutations on accounts with a tracked `current_balance` and no email-reported `available_balance`, the system SHALL keep `accounts.current_balance` and `transactions.balance_delta` synchronized:
- `POST /api/transactions` and `POST /api/accounts/{id}/mark-paid` SHALL record `balance_delta` and advance `balance_updated_at` only to the transaction's own timestamp/date (never jumping to wall-clock `now` for backdated entries).
- `PUT /api/transactions/{id}`, `POST /api/transactions/{id}/category-type`, `apply_admin_review_to_email_log`, and `reconcile_internal_transfers` (card payment flips) SHALL apply the net delta difference (`new_delta - old_balance_delta`) atomically. Note-only edits on rows with `balance_delta = NULL` MUST NOT alter `current_balance`.
- `DELETE /api/transactions/{id}` SHALL revert `balance_delta` when present (leaving `current_balance` untouched if `balance_delta` is `NULL` or `available_balance` is set).
- `reprocess_email_log` SHALL revert the previous account's `balance_delta` when a transaction moves to a different `account_id`.
- `commit_statement_import` SHALL update `current_balance` and `balance_delta` chronologically for newly imported rows without double-counting rows on or before an imported `available_balance` snapshot.

#### Scenario: Balance drop corrects misclassified credit to debit
- **GIVEN** a bank account has `current_balance: 7676.00`
- **WHEN** a newer transaction email for `418.00` reports `available_balance: 7258.00` even if initially parsed as `credit`
- **THEN** the system flips `direction` to `debit` (and `income` to `expense`) and updates `accounts.current_balance` to `7258.00`

#### Scenario: Editing, flipping, and deleting transactions adjust account balance
- **GIVEN** a bank account with `current_balance: 10000.00` has a manual debit transaction for `1000.00` (`balance_delta: -1000.00`, balance `9000.00`)
- **WHEN** the user edits the amount to `1500.00`, flips it to `credit`, and then deletes it
- **THEN** `accounts.current_balance` transitions `9000.00 → 8500.00 → 11500.00 → 10000.00`

### Requirement: Unseen Card Alias Detection and Account Linking
When ingestion encounters a 4-digit `account_identifier` (e.g. a virtual or tokenized card) that matches no active account's `identifier` or linked `card_aliases` entry, the system SHALL record it in `card_aliases` with `account_id = NULL`, scoped to the owner (or shared when from a joint mailbox). The **Accounts** tab SHALL display detected cards via `GET /api/card-aliases` and allow users to link/unlink them via `POST /api/card-aliases/{id}/link` (optionally reassigning existing visible bills). Partner private aliases and accounts MUST return `404` on direct access and remain excluded from listings.

#### Scenario: Linking unseen card routes future emails and updates bills
- **GIVEN** an incoming bill for `Google Clouds` uses unseen card last-4 `3171`
- **WHEN** the owner links `3171` to their `Axis Select` card via `POST /api/card-aliases/{id}/link`
- **THEN** the existing bill is reassigned to `Axis Select` and future emails mentioning `3171` resolve directly to `Axis Select`

#### Scenario: Partner cannot view or link private unseen card
- **GIVEN** User 1 has a private unseen card alias `3171`
- **WHEN** User 2 calls `GET /api/card-aliases` or `POST /api/card-aliases/{id}/link`
- **THEN** `3171` is excluded from User 2's list and direct linking returns HTTP `404`
