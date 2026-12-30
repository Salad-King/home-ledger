# Transfer Reconciliation Specification

## Purpose
Prevent money moving between household accounts or paying credit card bills from being double-counted as genuine spending or income, while preserving strict privacy across personal accounts.

## Requirements

### Requirement: Cross-Account Transfer Pairing
The system SHALL expose `POST /api/transactions/reconcile-transfers` (and run automatically on transaction insert) to pair unmatched debit and credit legs across different household accounts with matching currency, amount (within tolerance `0.01`), and date gap up to `max_days` (default `2`). Both legs SHALL be marked `category_type = 'self_transfer'`, linked via `transfer_pair_id`, and classified as `same_user`, `cross_user`, or `joint`.

#### Scenario: Same-user bank transfer
- **GIVEN** User 1 debits `₹20,000` from Account A and credits `₹20,000` to Account B within 2 days
- **WHEN** `reconcile_internal_transfers()` runs
- **THEN** both rows are linked with `transfer_pair_id`, `category_type = 'self_transfer'`, and `transfer_kind = 'same_user'`
- **AND** neither leg inflates Spending or Income totals

#### Scenario: Same-account refund is not paired as transfer
- **GIVEN** a debit and matching credit occur on the same `account_id`
- **WHEN** `reconcile_internal_transfers()` runs
- **THEN** the two rows are not paired as an internal transfer

### Requirement: Counterparty-Based Transfer Detection
The system SHALL inspect newly saved transactions against other active household accounts' last-4 identifiers, custom names, and household users' display names, usernames, and email handles. When a counterparty matches, the transaction SHALL be marked `category_type = 'self_transfer'` with `category = 'Transfer'`.

#### Scenario: Transfer to partner name detected on single leg
- **GIVEN** User 1 sends money to a payee matching User 2's display name before User 2's credit email arrives
- **WHEN** `apply_counterparty_transfer_check()` runs on the debit transaction
- **THEN** the transaction is classified as `self_transfer` instead of genuine `expense`

### Requirement: Bank-to-Card Bill Payment Deduplication
The system SHALL pair matching bank debit outflows and credit card payment acknowledgment rows within `max_days` (at least `3` days) with matching currency and amount. The bank outflow row SHALL remain `bill_payment` while the card acknowledgment row SHALL be converted to a credit `self_transfer` with `transfer_kind = 'card_payment'` so the payment is recorded once and hidden from the default transactions list.

#### Scenario: Duplicate bank debit and card acknowledgment
- **GIVEN** Axis bank records a `₹17,417.00` debit for `SBI Cards and Payme` and SBI Card sends a `₹17,417.00` payment success acknowledgment on the same day
- **WHEN** `reconcile_card_payments()` runs
- **THEN** the bank row stays `bill_payment` (debit), the card row becomes `self_transfer` (credit, `transfer_kind = 'card_payment'`), and only the bank row appears by default in `GET /api/transactions`

### Requirement: Settlement Propagation Across Paired Legs
When a user marks one leg of a paired cross-user transfer as `settlement` via `POST /api/transactions/{id}/category-type`, the system SHALL sync `category_type = 'settlement'`, `transfer_kind = 'settlement'`, and `settlement_to_user_id` to its paired leg without exposing the partner's private merchant or account details.

#### Scenario: Mark paired transfer as settlement
- **GIVEN** a debit row and credit row are linked via `transfer_pair_id` with `transfer_kind = 'cross_user'`
- **WHEN** the payer marks the debit row as `settlement`
- **THEN** both rows update to `settlement` and the Month-End Reconciliation adjusts the balance owed
