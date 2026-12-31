# Auth and Privacy Specification

## Purpose
Enforce household authentication, session management, and strict server-side isolation between personal and joint financial data for a two-person household.

## Requirements

### Requirement: Household Setup and Authentication
The system SHALL require authentication for all `/api/*` endpoints except `/api/health`, `/api/auth/status`, `/api/auth/setup`, `/api/auth/login`, `/api/auth/logout`, and `/api/demo/seed`. Passwords SHALL be hashed with `scrypt`, and sessions SHALL use HMAC-signed tokens persisted via HTTP-only `SameSite=Lax` cookies (`hl_session`) or `Authorization: Bearer` headers.

#### Scenario: Initial household setup
- **GIVEN** the database contains zero users
- **WHEN** a user submits `POST /api/auth/setup` with a valid username (2+ chars) and password (6+ chars)
- **THEN** the system creates the admin user, optionally creates a partner user, provisions a default `Joint Household` account, and issues a session cookie
- **AND** subsequent calls to `POST /api/auth/setup` return HTTP `409`

#### Scenario: Unauthenticated API access
- **GIVEN** a client has no valid `hl_session` cookie or Bearer token
- **WHEN** the client requests `GET /api/transactions` or `GET /api/dashboard`
- **THEN** the system responds with HTTP `401`

### Requirement: Strict Server-Side Personal Data Isolation
The system SHALL exclude the partner's personal accounts, unshared personal transactions, private bills, private stories, and private mailboxes from every list endpoint and aggregate calculation. Direct access or mutation targeting another user's private record SHALL return HTTP `404`.

#### Scenario: Partner attempts to view or share a private transaction
- **GIVEN** User 1 owns a personal transaction with `is_shared = 0`
- **WHEN** User 2 queries `GET /api/transactions` or `GET /api/dashboard`
- **THEN** the transaction and its amounts are omitted from all results and totals
- **AND** when User 2 calls `POST /api/transactions/{id}/share` or `DELETE /api/transactions/{id}`, the system responds with HTTP `404`

#### Scenario: Partner alert channels remain private
- **GIVEN** User 1 has saved `ntfy_topic`, `telegram_chat_id`, and `webhook_url`
- **WHEN** User 2 requests `GET /api/users`
- **THEN** User 1's `ntfy_topic`, `telegram_chat_id`, and `webhook_url` fields are returned as empty strings

### Requirement: Joint Data Default Visibility
The system SHALL expose all accounts, transactions, and stories marked as `joint` (or `is_shared = 1`) to both household members by default.

#### Scenario: Joint account visibility
- **GIVEN** an account has `owner_type = 'joint'`
- **WHEN** either household member queries `GET /api/accounts`, `GET /api/transactions`, or `GET /api/dashboard`
- **THEN** the joint account and its transactions are visible to both users

### Requirement: Admin-Only Sync and Settings Access
Only users with `role = 'admin'` SHALL see **Sync & Settings** and **Sync**, and only admins SHALL access `/api/settings/llm*`, `/api/mailboxes*`, `/api/judge/*`, `/api/regex-rules*`, `/api/email-logs`, `/api/sync`, `/api/ingest/email`, `/api/profile/notifications`, and `POST /api/users`. Admins SHALL view and manage all users' mailboxes, email logs, and alert channels. Non-admins SHALL receive HTTP `403`.

#### Scenario: Non-admin member blocked from Sync & Settings API
- **GIVEN** User 2 has `role = 'member'`
- **WHEN** User 2 requests `GET /api/mailboxes`, `GET /api/email-logs`, `POST /api/sync`, `POST /api/settings/llm`, or `POST /api/profile/notifications`
- **THEN** the server responds with HTTP `403` and the UI hides **Sync & Settings** and **Sync**

### Requirement: Persistent Secret Key Fallback
The system SHALL read `SECRET_KEY` from the environment when provided, or generate and persist a random 32-byte hex key at `<data_dir>/.secret_key` with mode `0600` so sessions survive container restarts.

#### Scenario: Container restart without SECRET_KEY env var
- **GIVEN** `SECRET_KEY` is unset and `<data_dir>/.secret_key` exists
- **WHEN** the server restarts
- **THEN** it loads the existing `.secret_key` and existing user sessions remain valid
