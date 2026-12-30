# Stories Specification

## Purpose
Group related debits and reimbursements into standalone transaction stories (such as buying an appliance for parents) strictly as a descriptive record with net-balance tracking, without altering monthly totals, investments, splits, or map pins.

## Requirements

### Requirement: Story CRUD and Privacy Scoping
The system SHALL provide `GET /api/stories`, `POST /api/stories`, `PUT /api/stories/{id}`, and `DELETE /api/stories/{id}`. Private stories (`is_shared = 0`) SHALL only be visible to their owner, and deleting a story SHALL preserve all underlying transactions.

#### Scenario: Create descriptive story
- **GIVEN** an authenticated user submits `POST /api/stories` with `title: "Buy TV for parents"` and `is_shared: false`
- **WHEN** the story is created
- **THEN** it appears only for that user with status `open` and `total_debit: 0`, `total_credit: 0`, `net: 0`

### Requirement: Linking and Net Balance Calculation
The system SHALL allow linking and unlinking visible transactions via `POST /api/stories/{id}/transactions` and `DELETE /api/stories/{id}/transactions/{txn_id}` with optional per-link `note` text. Story responses SHALL return `total_debit`, `total_credit`, and `net = total_credit - total_debit`.

#### Scenario: Track TV purchase and family reimbursements
- **GIVEN** a story links a `₹1,45,000` debit and two `₹75,000` credits
- **WHEN** the user requests `GET /api/stories`
- **THEN** the story reports `total_debit: 145000.0`, `total_credit: 150000.0`, and `net: 5000.0`

### Requirement: Stories Never Alter Monthly Aggregates
Transactions linked to any story (even legacy stories with `exclude_from_totals = 1`) SHALL continue counting normally in dashboard spends, investments, income, shared home totals, splits, and map pins. Stories serve strictly as a grouping record.

#### Scenario: Investment and shared expense in a story still count
- **GIVEN** an investment debit and a shared home expense are linked to a story with legacy `exclude_from_totals = 1`
- **WHEN** the user loads `GET /api/dashboard` and `GET /api/timeline/map`
- **THEN** the investment remains counted in `personal.investments`, the expense remains in `home.total_expenses`, and the expense remains visible on the map

### Requirement: Searchable Story Transaction Linker
The UI modal for linking a transaction to a story SHALL provide a live debounced search input querying `GET /api/transactions?q=...` across merchant, amount, date, card name, and last-4 digits rather than forcing users to scroll an unfiltered list.

#### Scenario: Search by amount inside story modal
- **GIVEN** a user opens **Link Transaction to Story**
- **WHEN** the user types `75000`
- **THEN** only matching transactions are displayed for selection
