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
The system SHALL store optional `current_balance`, `credit_limit`, and `balance_updated_at` on each account, editable via `POST /api/accounts` and `PUT /api/accounts/{id}`. When an email includes an `available_balance`, the system SHALL compare it against the account's previous balance (for chronologically newer/equal non-credit-card transactions) to correct `direction` (`debit` if decreased, `credit` if increased) and update `current_balance`.

#### Scenario: Balance drop corrects misclassified credit to debit
- **GIVEN** a bank account has `current_balance: 7676.00`
- **WHEN** a newer transaction email for `418.00` reports `available_balance: 7258.00` even if initially parsed as `credit`
- **THEN** the system flips `direction` to `debit` (and `income` to `expense`) and updates `accounts.current_balance` to `7258.00`
