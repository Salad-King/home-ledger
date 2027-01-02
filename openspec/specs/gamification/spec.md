# Gamification Specification

## Purpose
Provide an honest, persisted, zero-dependency gamification engine (`hearthledger/gamification.py`) backed by four additive SQLite tables (`gamification_state`, `gamification_events`, `gamification_badges`, `home_challenges`) that rewards consistent bookkeeping across iOS, Android, and Web while preserving strict per-user privacy and non-fatal financial writes.

## Requirements

### Requirement: Timezone-Aware Local Clock and Level Curve
All date, ISO week (`YYYY-Www`), and month (`YYYY-MM`) keys MUST derive from `local_today()` using `get_local_tz()`. User levels MUST follow `level = floor(sqrt(total_xp / 100)) + 1` with titles `Ledger Rookie` (1), `Pulse Starter` (2), `Smart Saver` (3), `Momentum Builder` (4), `Budget Tactician` (5), `Portfolio Pilot` (7), `Wealth Architect` (10), and `Household CFO` (15+).

#### Scenario: Level computation at threshold boundaries
- **GIVEN** a user has `0 XP`, `100 XP`, `1600 XP`, and `8100 XP`
- **WHEN** `compute_level()` runs
- **THEN** it returns Level 1 (`Ledger Rookie`), Level 2 (`Pulse Starter`), Level 5 (`Budget Tactician`), and Level 10 (`Wealth Architect`) with accurate `level_floor_xp`, `next_level_xp`, and `progress_pct`

### Requirement: Idempotent XP Ledger and Streak Tracking
Every XP award MUST insert into `gamification_events` with a `UNIQUE` `dedup_key` via `INSERT OR IGNORE` so duplicate triggers never double-award XP. Daily pulse check-ins SHALL grant `+10` base XP plus a 7-day streak bonus (`+5` per 7 days, capped at `+25`), increment `checkin_streak` on consecutive local days, and reset to `1` after a missed day.

#### Scenario: Duplicate daily pulse check-in is idempotent
- **GIVEN** a user claims `POST /api/gamification/checkin` twice on the same local date
- **WHEN** the second request completes
- **THEN** `already_checked_in` is `true`, `delta.xp_gained` is `0`, `checkin_streak` stays unchanged, and no duplicate row is written to `gamification_events`

### Requirement: Anti-Farming Guards for Bills, Splits, and Needs Review
Bill XP (`bill_paid` `+25`, `bill_ontime` `+15`, `ontime_bill_streak`, and `bill_crusher` quest `+35`) MUST fire only on a transition to `status = 'paid'` (never `'partial'` or re-paying an already-paid bill). Late full payment (`paid_date > due_date`) MUST reset `ontime_bill_streak` to `0`. `split_settled` (`+20`) MUST fire only on `is_settled` `0 -> 1`. `review_zero` (`+30`) MUST fire only when visible `needs_review` transitions `> 0 -> 0`.

#### Scenario: Partial bill payment awards no XP
- **GIVEN** a pending bill of ₹1,000 receives a partial payment of ₹400 (`status = 'partial'`)
- **WHEN** `POST /api/bills/{id}/mark-paid` runs
- **THEN** no `bill_paid` or `bill_ontime` event is awarded and `ontime_bill_streak` is unchanged

#### Scenario: Passive edit at zero Needs Review awards no review_zero XP
- **GIVEN** a user already has `0` visible `needs_review` items
- **WHEN** a review update or `GET /api/gamification` runs
- **THEN** no `review_zero` event (`+30 XP`) or `zero_inbox` badge is granted

### Requirement: Month-End Evaluation for Budget Guardian and Spend Caps
Active-month budgets and `home_spend_cap` challenges MUST display live `"on_track"` / `"over"` status without awarding completion XP on day 1 when spend is `₹0`. Budget Guardian (`+50 XP`, `under_budget_streak`, `budget_keeper` badge) and `home_spend_cap` challenge rewards (`+75 XP`) MUST evaluate strictly after the month closes (`month < real_month`), once per closed month.

#### Scenario: Day-1 spend cap stays on_track without instant XP
- **GIVEN** a user creates a `home_spend_cap` challenge for the current active month while home spend is `₹0`
- **WHEN** `GET /api/gamification` evaluates the challenge
- **THEN** `status` is `"on_track"`, `is_completed` is `0`, and no `challenge_complete` XP is awarded

#### Scenario: Closed month under cap awards challenge XP once
- **GIVEN** a `home_spend_cap` challenge exists for the closed prior month with `home.total_expenses <= target_value`
- **WHEN** `GET /api/gamification` runs in the next month
- **THEN** `status` becomes `"completed"` and `+75 XP` is awarded with dedup key `challenge_month:{user_id}:{month}:home_spend_cap`

### Requirement: Fourteen Custom SVG Badges and Baseline Seeding
The engine SHALL define 14 badges (`first_checkin`, `streak_7`, `streak_30`, `first_bill_paid`, `bill_streak_5`, `zero_inbox`, `split_settler`, `budget_keeper`, `savings_20`, `savings_35`, `portfolio_starter`, `fd_builder`, `level_5`, `level_10`), awarding `+35 XP` once per unlock. Existing `portfolio_starter` and `fd_builder` holdings/deposits MUST seed silently on `GET /api/gamification` with `award_xp = False` and no celebratory popup. Savings-rate badges MUST trigger only when `income > 0`.

#### Scenario: Existing holdings seed silently without XP burst
- **GIVEN** a user already tracks a portfolio holding before their first gamification read
- **WHEN** `GET /api/gamification` runs
- **THEN** `portfolio_starter` is marked `unlocked: true` with no `+35 XP` event added

### Requirement: Shared Home Challenges with Server-Fixed Rewards
Both household users SHALL be able to create, update, and delete shared monthly challenges (`home_spend_cap`, `shared_bills_paid`, `shared_txn_target`). Challenge `reward_xp` MUST be server-fixed at `75`, ignoring client-supplied values, and reward deduplication MUST key on `challenge_month:{user_id}:{month}:{metric}` so deleting and recreating a challenge cannot farm XP. Challenge metrics MUST aggregate strictly from joint/shared records (`owner_type = 'joint'` or `is_shared = 1`).

#### Scenario: Private personal expenses excluded from home spend cap
- **GIVEN** `user1` logs an unshared personal expense of ₹50,000
- **WHEN** `user2` fetches `GET /api/gamification` for a `home_spend_cap` challenge
- **THEN** `current_value` excludes `user1`'s unshared transaction completely

#### Scenario: Delete and recreate cannot double-award challenge XP
- **GIVEN** a user already earned `+75 XP` for `shared_bills_paid` in month `M`
- **WHEN** the challenge is deleted and recreated with the same metric for month `M`
- **THEN** no second `challenge_complete` XP event is recorded

### Requirement: Strict Per-User Privacy and Cross-User Delta Withholding
Every personal gamification table (`gamification_state`, `gamification_events`, `gamification_badges`) and preference endpoint MUST filter strictly by the authenticated `user_id`. When an actor marks a bill paid that is assigned to another household member, XP credits `assigned_to_user_id` server-side while the actor's HTTP response MUST withhold the other user's gamification delta (`gamification: null` or excluded).

#### Scenario: Partner cannot see personal XP, streaks, or events
- **GIVEN** `user1` earns XP, unlocks badges, and updates `motion_mode`
- **WHEN** `user2` calls `GET /api/gamification`
- **THEN** `user2` receives only their own XP, streaks, events, badges, and preferences

#### Scenario: Paying a partner-assigned bill withholds partner delta
- **GIVEN** a bill is assigned to `user2` and `user1` marks it paid
- **WHEN** `POST /api/bills/{id}/mark-paid` returns to `user1`
- **THEN** `user2` receives the bill XP server-side and `user1`'s response contains `"gamification": null`

### Requirement: Non-Fatal Mutation Hooks and Authenticated API Contracts
All `/api/gamification*` routes (`GET /api/gamification?month=YYYY-MM`, `POST /api/gamification/checkin`, `POST /api/gamification/preferences`, `POST /api/gamification/challenges`, `DELETE /api/gamification/challenges/{id}`) MUST require authentication (`401` otherwise). Mutation hooks (`bill_paid`, `split_settled`, `review_item`, `snapshot`, `market_sync`) MUST run through `safe_record_gamification()`, catching exceptions and returning `None` so core financial writes never fail.

#### Scenario: Unauthenticated request rejected
- **GIVEN** a client has no valid session cookie
- **WHEN** it requests `GET /api/gamification` or `POST /api/gamification/checkin`
- **THEN** the server responds with HTTP `401`

#### Scenario: Gamification failure does not abort financial write
- **GIVEN** `record_action()` raises an unexpected exception
- **WHEN** a user marks a bill paid or logs a balance snapshot
- **THEN** the financial write commits successfully with HTTP `200`/`201` and `"gamification": null`

### Requirement: Live Quests Derived from Real State
`GET /api/gamification?month=YYYY-MM` SHALL evaluate quests, streaks, and XP against the real current local date/month (and closed `M-1` for month-end goals), using `?month=` strictly for challenge display scoping. Live quests (`daily_pulse`, `clear_review`, `bill_crusher`, `balance_check`, `budget_guardian`, `split_settler`) MUST reflect real database state, and balance check (`market_sync`, `+5 XP`) MUST remain available to both members and admins via `POST /api/indmoney/refresh-prices`.

#### Scenario: Viewing a past month does not alter live streak evaluation
- **GIVEN** today is in `2027-01` and the user requests `GET /api/gamification?month=2026-10`
- **WHEN** the snapshot builds quests and challenge views
- **THEN** `challenges` reflect `2026-10` while `daily_pulse`, `bill_crusher`, and streak state evaluate against `2027-01`
