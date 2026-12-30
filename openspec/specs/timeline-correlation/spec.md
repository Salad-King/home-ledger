# Timeline Correlation Specification

## Purpose
Correlate transaction timestamps with a user's locally imported Google Maps Timeline export (Android `Timeline.json`, iOS `location-history.json`, or legacy Takeout `Semantic Location History`) so users can see where money was spent without any external API calls or leaking location history to their partner.

## Requirements

### Requirement: Local Multi-Format Timeline Import
The system SHALL import visit segments from Android `Timeline.json` (`semanticSegments[].visit` with degree-formatted `latLng`), iOS `location-history.json` (`geo:lat,lng`), and legacy Takeout (`timelineObjects[].placeVisit` with `latitudeE7`/`longitudeE7`) via `POST /api/timeline/import` or CLI `import-timeline`, deduplicating idempotently per user. The web UI SHALL strip `rawSignals` GPS breadcrumbs in the browser before upload.

#### Scenario: Import Android Timeline.json visit
- **GIVEN** an authenticated user uploads an Android `Timeline.json` containing a visit segment at `"12.9352°, 77.6245°"`
- **WHEN** `POST /api/timeline/import` processes the payload
- **THEN** the visit is stored in `timeline_visits` scoped to that user and `rawSignals` are ignored

### Requirement: Transaction Timestamp Extraction and Fallback
The parser SHALL extract normalized 24-hour `HH:MM` transaction times (`txn_time`) from email text (e.g. `at 03:47:36 IST`, `07:24 PM`). When `txn_time` is absent, email ingestion SHALL fall back to the IMAP `Date` header timestamp (`received_at`) within 2 days of `txn_date`.

#### Scenario: Time extracted from autopay email
- **GIVEN** an email contains `"on 04-12-2026 at 03:47:36 IST"`
- **WHEN** `parse_time()` evaluates the text
- **THEN** it returns `"03:47"`

### Requirement: Exact, Nearby, and Same-Day Visit Correlation
The system SHALL correlate each user's transactions against their own `timeline_visits` in priority order: `exact` (timestamp inside `[start_epoch, end_epoch]`, offset `0`), `nearby` (nearest visit boundary within `window_minutes`, default `45`), and `same_day` (only when no time exists and the day has a single visit or single non-`HOME` visit).

#### Scenario: Transaction falls inside a visit window
- **GIVEN** a transaction occurs at `2026-12-20 14:15` and a visit spans `14:00` to `15:00`
- **WHEN** correlation runs
- **THEN** the transaction records `location_match_type = 'exact'`, `location_offset_min = 0`, and the visit coordinates

### Requirement: Custom Saved Place Labels and Spend Summary
The system SHALL allow users to save custom labels (`POST /api/timeline/places`) with a radius in meters (default `150m`) or `place_id`, retroactively relabeling matching visits and transactions. `GET /api/timeline/summary` SHALL aggregate genuine `expense` debits by place (excluding pass-through stories).

#### Scenario: Naming a mall retroactively updates spend summary
- **GIVEN** User 1 has a correlated expense at `12.9352, 77.6245`
- **WHEN** User 1 saves a custom place label `"Forum Mall"` at those coordinates
- **THEN** matching visits and transactions update to `"Forum Mall"` and `GET /api/timeline/summary` reports total spend under `"Forum Mall"`

### Requirement: Strict Location Privacy Isolation
A user's `timeline_visits`, `saved_places`, and `/api/timeline/*` endpoints SHALL be strictly scoped to `user_id`. Even when a personal transaction is marked `is_shared = 1` (Home Expense), `GET /api/transactions` SHALL strip all `location_*` fields when `location_visit_user_id != requesting_user_id`.

#### Scenario: Partner cannot see location of a shared Home transaction
- **GIVEN** User 1's personal transaction is marked `is_shared = 1` and matched to User 1's Timeline visit
- **WHEN** User 2 queries `GET /api/transactions?scope=home` or `GET /api/timeline/summary`
- **THEN** User 2 receives the transaction with `location_lat: null` and `location_label: ""`, and an empty `places` summary

### Requirement: Interactive Expense Map Exploration
The system SHALL expose `GET /api/timeline/map` returning clustered place pins (coordinates, label, totals, and full transaction lists) plus matched/unmatched stats, strictly scoped to the requesting user. The web UI SHALL provide a **Map** tab powered by Leaflet and OpenStreetMap tiles with scaled markers, scope/period/type filters, popups with `Label Place`, and synced hotspot cards.

#### Scenario: User explores clustered expenses on the map
- **GIVEN** User 1 has correlated expenses at `"Forum Mall"`
- **WHEN** User 1 requests `GET /api/timeline/map?month=2026-12&scope=all`
- **THEN** the response includes a `"Forum Mall"` pin containing its transactions and spend total
- **AND** User 2 receives zero pins for User 1's private timeline matches
