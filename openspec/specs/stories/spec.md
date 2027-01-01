# Stories Specification

## Purpose
Group related debits and reimbursements into standalone transaction stories (such as buying an appliance for parents) with net-balance tracking, defaulting to record-only while allowing opt-in exclusion from monthly totals and maps.

## Requirements

### Requirement: Story CRUD and Privacy Scoping
The system SHALL provide `GET /api/stories`, `POST /api/stories`, `PUT /api/stories/{id}`, and `DELETE /api/stories/{id}`. New stories SHALL default to `exclude_from_totals = 0`. Private stories (`is_shared = 0`) SHALL only be visible to their owner, and deleting a story SHALL preserve all underlying transactions.

#### Scenario: Create record-only story by default
- **GIVEN** an authenticated user submits `POST /api/stories` with `title: "Buy TV for parents"` and `is_shared: false`
- **WHEN** the story is created
- **THEN** it defaults to `exclude_from_totals: false` with status `open` and `total_debit: 0`, `total_credit: 0`, `net: 0`

### Requirement: Linking and Net Balance Calculation
The system SHALL allow linking and unlinking visible transactions via `POST /api/stories/{id}/transactions` and `DELETE /api/stories/{id}/transactions/{txn_id}` with optional per-link `note` text. Story responses SHALL return `total_debit`, `total_credit`, and `net = total_credit - total_debit`.

#### Scenario: Track TV purchase and family reimbursements
- **GIVEN** a story links a `₹1,45,000` debit and two `₹75,000` credits
- **WHEN** the user requests `GET /api/stories`
- **THEN** the story reports `total_debit: 145000.0`, `total_credit: 150000.0`, and `net: 5000.0`

### Requirement: Opt-In Exclusion from Monthly Totals and Map
When a story is explicitly marked `exclude_from_totals = 1` (at creation or via the story card toggle calling `PUT /api/stories/{id}`), linked transactions SHALL be excluded from dashboard spends, investments, income, shared home totals, and map pins. Unmarked stories SHALL leave all totals unaffected.

#### Scenario: Toggle exclusion on a pass-through story
- **GIVEN** a debit transaction is linked to a story with `exclude_from_totals = 0`
- **WHEN** the owner updates the story with `exclude_from_totals: true`
- **THEN** the transaction is excluded from `GET /api/dashboard` totals and `GET /api/timeline/map` pins until re-included

### Requirement: Searchable Story Transaction Linker
The UI modal for linking a transaction to a story SHALL provide a live debounced search input querying `GET /api/transactions?q=...` across merchant, amount, date, card name, and last-4 digits rather than forcing users to scroll an unfiltered list.

#### Scenario: Search by amount inside story modal
- **GIVEN** a user opens **Link Transaction to Story**
- **WHEN** the user types `75000`
- **THEN** only matching transactions are displayed for selection

### Requirement: Monthly Grouping and Collapsed Past Months
The **Stories** tab SHALL group stories by month, keeping current and future months expanded while auto-collapsing completed past months (`< current real month`) inside `<details>` blocks with a monthly summary header.

#### Scenario: Completed month stories auto-collapse
- **GIVEN** stories exist in a completed past month and the current month
- **WHEN** the user opens **Stories**
- **THEN** the past month group starts collapsed with its summary header while the current month group stays expanded
