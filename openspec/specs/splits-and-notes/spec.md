# Splits and Notes Specification

## Purpose
Provide a dedicated **Splits** view for splitting any transaction using 50/50%, custom percentages, exact amounts, or share weights, allow attaching searchable notes to any transaction, and make the interactive **Map** the default landing view.

## Requirements

### Requirement: Dedicated Splits View and Balance Summary
The system SHALL expose `GET /api/splits` returning visible splits, per-user balances, per-split impact metadata (`impact_text`, `impact_amount`, `impact_from_user_id`, `impact_to_user_id`), and settle-up lines. The **Splits** tab SHALL render one compact summary card and a simple tap-to-expand list of split rows, highlighting owing amounts in red and owed-to-you amounts in green.

#### Scenario: Viewing active splits and net balance
- **GIVEN** User 1 paid a `₹3,000` transaction split between User 1 and User 2
- **WHEN** User 2 opens **Splits** (`GET /api/splits`)
- **THEN** User 2 sees the split breakdown, their negative net balance highlighted in red, and a red settle-up line showing how much User 2 owes User 1

### Requirement: Automatic Carry-Over of Unsettled Splits
When `GET /api/splits?month=YYYY-MM` is requested, the system SHALL include all splits from that month plus any unsettled split (`is_settled = 0`) from earlier months, flagged with `carried_over: true`. Marking a split settled via `POST /api/transactions/{id}/split/settle` SHALL exclude it from the active running balance and stop carry-over into subsequent months.

#### Scenario: Unsettled December split carries into January
- **GIVEN** an unsettled split exists on `2026-12-20`
- **WHEN** the user views `GET /api/splits?month=2027-01`
- **THEN** the split appears with `carried_over: true` and contributes to January's settle-up balance
- **AND** after `POST /api/transactions/{id}/split/settle` with `is_settled: true`, it no longer carries over into `2027-01`

### Requirement: Four Split Calculation Modes
The system SHALL expose `POST /api/transactions/{id}/split` supporting `equal_50_50`, `custom_pct` (sum ≈ `100%`), `exact_amount` (sum ≈ total), and `shares`, adjusting rounding remainders so `owed_amount` sums strictly to `total_amount`. Deleting a split SHALL preserve the transaction. The modal SHALL label rows `<Name> owes`, offer `50 / 50` and `100% for <User>` presets, and show a live net-impact preview.

#### Scenario: Split by shares with exact rounding
- **GIVEN** a transaction totals `₹100.00`
- **WHEN** it is split with `split_type: "shares"` using weights `2` and `1`
- **THEN** participant owed amounts are `66.67` and `33.33`, summing strictly to `100.00`

#### Scenario: Invalid percentage total rejected
- **GIVEN** a user submits `custom_pct` values summing to `90%`
- **WHEN** `POST /api/transactions/{id}/split` validates the payload
- **THEN** the endpoint returns HTTP `400`

### Requirement: Transaction Notes and Search
The system SHALL allow owners (or either user on joint rows) to save or clear a note (up to 500 chars) on any transaction via `POST /api/transactions/{id}/note`, returning HTTP `404` for unauthorized access to another user's private row. Saved notes SHALL render on transaction rows and be matched by `GET /api/transactions?q=`.

#### Scenario: Add and search a transaction note
- **GIVEN** User 1 saves note `"Ordered with warranty card"` on a transaction
- **WHEN** User 1 searches `GET /api/transactions?q=warranty`
- **THEN** the transaction is returned with its `notes` field populated

### Requirement: Overview Default View and Dedicated Map Tab
The web UI SHALL load **Overview** as the default active tab (`tab: "overview"`) without embedding the map widget on Overview, and keep the dedicated **Map** page as the last tab with a **Full Screen** overlay toggle (`Esc` or button to exit).

#### Scenario: First load opens Overview cleanly
- **GIVEN** an authenticated user opens HearthLedger
- **WHEN** initial bootstrap finishes
- **THEN** the **Overview** tab is active by default without an embedded map widget
- **AND** the dedicated **Map** page sits as the last tab with a **Full Screen** toggle

### Requirement: Monthly Grouping and Collapsed Past Months
The **Splits** tab SHALL group split rows by `YYYY-MM` month. Current and future months SHALL render expanded by default, while completed past months (`< current real month`) SHALL auto-collapse inside a `<details>` block with a monthly summary header (settled/open count, net delta, and volume).

#### Scenario: Past month auto-collapses with summary
- **GIVEN** splits exist in both `2026-12` and `2027-01` when the current month is `2027-01`
- **WHEN** the user opens **Splits**
- **THEN** `2027-01` is expanded and `2026-12` is collapsed showing its summary header
