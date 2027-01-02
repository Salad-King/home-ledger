# Transactions and Splits Specification

## Purpose
Support private-to-home expense sharing with exact-amount or percentage splits, customizable transaction types (including refunded, borrowed, and settlement), searchable listings, and accurate month-end reconciliation.

## Requirements

### Requirement: Transaction Categories, Direction Defaults, and Manual Editing
The system SHALL allow owners (or either user for joint rows) to edit transactions via `PUT /api/transactions/{id}` or reclassify via `POST /api/transactions/{id}/category-type` into `expense`, `credit`, `income`, `investment`, `self_transfer`, `settlement`, `borrowed`, `bill_payment`, or `refunded`. Changing `category_type` SHALL apply sensible default `direction` and generic `category` via `TXN_TYPE_DEFAULTS` (e.g., `expense`→`debit`/`General`, `credit`→`credit`/`Credit`, `income`→`credit`/`Income`, `investment`→`debit`/`Investments`, `bill_payment`→`debit`/`Bill Payment`, `refunded`→`credit`/`Refunded`) unless explicitly overridden by the user.

#### Scenario: Switching Income to Expense flips direction to debit
- **GIVEN** a transaction has `direction: "credit"` and `category_type: "income"`
- **WHEN** the owner updates `category_type` to `"expense"` without specifying `direction`
- **THEN** `direction` updates to `"debit"`, `category` defaults to `"General"`, and the UI renders `−` instead of `+`

#### Scenario: Mark cancelled order as refunded
- **GIVEN** a credit card debit transaction for `₹1,41,588.00` was cancelled and refunded without a refund email
- **WHEN** the owner updates its type to `refunded`
- **THEN** the transaction stays visible with strikethrough styling and is excluded from monthly expense and home totals

#### Scenario: Mark cross-transfer as borrowed
- **GIVEN** a transfer between accounts represents borrowed money
- **WHEN** the owner updates its type to `borrowed`
- **THEN** its `category_type` and linked `transfer_pair_id` leg (if present) update to `borrowed`, `is_shared` resets to `0`, and its debit sum is surfaced separately as `borrowed_total` instead of genuine spend

### Requirement: Exact-Amount and Percentage Home Share Splits
The system SHALL allow owners of personal transactions to toggle sharing via `POST /api/transactions/{id}/share` using `joint_covered` (100% Home), `split_50_50`, or `custom` exact `home_share_amount` (with fallback to `home_share_pct`). When `home_share_amount` is set, analytics SHALL use `COALESCE(home_share_amount, amount * home_share_pct / 100.0)` and leave the remainder private.

#### Scenario: Split a single personal purchase by exact amount
- **GIVEN** User 1 has a personal transaction of `₹5,977.70`
- **WHEN** User 1 shares it with `split_mode: "custom"` and `home_share_amount: 2500.00`
- **THEN** `₹2,500.00` counts toward Home Expenses and Month-End Reconciliation, and `₹3,477.70` remains private to User 1

### Requirement: Two-Person Month-End Reconciliation
The system SHALL calculate each partner's personal-covered Home Expenses plus joint spends on `GET /api/dashboard` and compute the net amount owed between two users as `(p1 - p2) / 2 - settlements_u2_to_u1 + settlements_u1_to_u2`.

#### Scenario: Recorded settlement reduces month-end balance owed
- **GIVEN** User 1 covered `₹10,000` of personal Home Expenses and User 2 covered `₹0` (User 2 owes `₹5,000`)
- **WHEN** User 2 marks a `₹3,000` debit to User 1 as `settlement`
- **THEN** the Month-End Reconciliation updates to show User 2 owes User 1 `₹2,000.00`

### Requirement: Broad Search and Redundant Card-Ack Filtering
`GET /api/transactions` SHALL match `?q=` against merchant, description, category, notes, amount, date, account name, and last-4 identifier, and SHALL support `?needs_review=1` (returning `needs_review_count`) joined from `email_logs`. By default, redundant credit-card payment acknowledgment rows (`transfer_kind = 'card_payment'`, `direction = 'credit'`, `category_type = 'self_transfer'`) SHALL be hidden unless `show_card_acks=1` is passed.

#### Scenario: Search by exact amount or card last-4
- **GIVEN** transactions exist across multiple cards
- **WHEN** the user queries `GET /api/transactions?q=1234` or `GET /api/transactions?q=2500.5`
- **THEN** matching visible transactions are returned

### Requirement: Date Dividers and Local Transaction Times
The Transactions view SHALL group entries under collapsible date dividers (`<details>`) showing the day label (`Today`, `Yesterday`, or formatted date), transaction count, and daily genuine expense total, sorted newest date and newest time first. Only today's group SHALL be expanded by default (previous days collapsed unless expanded by the user, or while searching / filtering `Needs Review`). `GET /api/transactions` SHALL derive missing `txn_time` values from `email_logs.received_at` converted to the configured local timezone (`TZ`, defaulting to `Asia/Kolkata`), and the UI SHALL display each row's 12-hour local time.

#### Scenario: Email timestamp converted from foreign offset to local time
- **GIVEN** a transaction has empty `txn_time` and `email_logs.received_at = "2026-12-30T22:02:49+08:00"` with `TZ=Asia/Kolkata`
- **WHEN** the user requests `GET /api/transactions`
- **THEN** the response reports `txn_time: "19:32"` and the UI displays `7:32 PM` under the `2026-12-30` date divider

### Requirement: Dashboard Stat Card Drilldowns
The system SHALL expose `GET /api/dashboard/breakdown?metric=home|personal_spends|investments|bills&month=YYYY-MM` returning the exact transactions or unpaid bills summing to each Overview stat card, respecting story exclusions and strict personal privacy (omitting partner private records and all location fields).

#### Scenario: Drilldown total matches Overview card
- **GIVEN** an authenticated user clicks **Home Expenses (Shared)**, **My Personal Spends**, **Investments This Month**, or **Unpaid Bills (Total Due)**
- **WHEN** the UI requests `GET /api/dashboard/breakdown`
- **THEN** the modal lists every contributing item with its counted amount and a `total` matching the corresponding `GET /api/dashboard` metric

### Requirement: Transaction Deletion with Privacy Isolation
The system SHALL allow owners (or either user on joint rows) to delete a transaction via `DELETE /api/transactions/{id}` from both the transaction row actions and the Edit modal, clearing stale `transfer_pair_id` and `email_logs.linked_txn_id` references and returning HTTP `404` for unauthorized access to another user's private row.

#### Scenario: Deleting another user's private transaction is rejected
- **GIVEN** User 1 owns a private transaction
- **WHEN** User 2 sends `DELETE /api/transactions/{id}`
- **THEN** the server responds with HTTP `404` and leaves the transaction intact

### Requirement: Balance After Transaction Display
For any account maintaining `current_balance` (`NOT NULL`), `GET /api/transactions` SHALL compute `balance_after` (and `balance_after_source`: `"email"` when anchored by `transactions.available_balance`, else `"computed"`) by walking backward chronologically over that account's full transaction history so filters/searches keep balances accurate. Accounts with `current_balance IS NULL` SHALL return `balance_after: null`. The UI SHALL display `Bal <amount>` (or `Avail <amount>` for credit cards) right beneath the transaction amount.

#### Scenario: Bank balance anchored by email snapshot stays accurate under search
- **GIVEN** a bank account has `current_balance: 8258.00` with Txn 1 (debit `100.00`), Txn 2 (debit `418.00`, `available_balance: 7258.00`), and Txn 3 (credit `1000.00`)
- **WHEN** the user requests `GET /api/transactions?q=Txn1`
- **THEN** Txn 1 reports `balance_after: 7676.00` (`"computed"`), while an unmaintained account returns `balance_after: null`
