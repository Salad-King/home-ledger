# Insights, Bookkeeping, Portfolio, and Deposits Specification

## Purpose
Provide personal and household bookkeeping insights, budgets with threshold alerts, net worth and portfolio tracking across Indian stocks, US stocks, Mutual Funds, and bank deposits (FD/RD), plus multi-currency FX conversion.

## Requirements

### Requirement: Cashflow, Budgets, Expandable Breakdown, and Threshold Alerts
The system SHALL compute monthly cashflow metrics (`refunds`, `other_credits`, `net_spend`, `savings`, `savings_rate_pct`) on `GET /api/dashboard`. Monthly budgets (`budgets` table, `GET/POST/DELETE /api/budgets`) SHALL support one or multiple `categories` per budget (with optional custom display name, `id` updates, and combined spend aggregation), return `available_categories` (default categories merged with visible expense and budget categories, strictly scoped per user), `txn_count`, and contributing `transactions[]` (including each transaction's `category`) for expandable rows under **Overview → Monthly Budgets**. The budget modal SHALL provide multi-select category chips plus inline custom category addition and editing. When spend crosses `40%`, `60%`, `80%`, or `95%` of a budget, the system SHALL emit a deduplicated alert (`budget_alerts_sent`) to alert channels (`priority="high"` at `>= 80%`).

#### Scenario: Budget alert fires once per threshold
- **GIVEN** a household budget has a `₹10,000` monthly limit
- **WHEN** expenses push spend past `₹8,200` (`82%`)
- **THEN** a high-priority `80%` threshold alert is queued once for that month without re-alerting on subsequent edits below `95%`

### Requirement: Indian Payroll Income Date Window
`GET /api/dashboard`, `GET /api/trends`, and `GET /api/fy-summary` SHALL count `income` credits occurring in the last 7 days of month `M-1` (`income_date_window()`, `INCOME_SHIFT_DAYS = 7`) toward month `M` so end-of-month salary settlements align with the spending month without double-counting.

#### Scenario: Late-December salary counts in January
- **GIVEN** a salary credit of `₹1,00,000` dated `2026-12-28`
- **WHEN** dashboards are requested for `2026-12` and `2027-01`
- **THEN** the `₹1,00,000` credit is excluded from `2026-12` income and included in `2027-01` income

### Requirement: Trends Start Month, Scope Filter, Recurring Detection, Merchant Rules, and Reconciliation
`GET /api/trends` SHALL default its reporting start month to `2027-01` (overridable via `app_settings.trends_start_month`) while leaving December 2026 accessible in Overview and Transactions, and SHALL accept `?scope=all|home|personal` without double-counting shared personal transactions (`all = home + personal`). The system SHALL also expose merchant auto-rules (`GET/POST/DELETE /api/merchant-rules`), recurring expense/SIP detection with `>3%` price-hike flags (`GET /api/recurring`), FY (`Apr–Mar`) tax-tag summaries (`GET /api/fy-summary`), CSV export (`GET /api/export/transactions.csv`), and bank statement CSV diff/commit (`POST /api/statement/preview`, `POST /api/statement/commit`).

#### Scenario: Trends omit incomplete December 2026 by default
- **GIVEN** `app_settings.trends_start_month` is unset
- **WHEN** a client requests `GET /api/trends?month=2027-01&months=6`
- **THEN** `start_month` is `"2027-01"` and the returned series starts at `2027-01`

### Requirement: Multi-Currency FX Rates and Manual Refresh
The system SHALL store FX conversion rates in `fx_rates`, refresh them hourly from `open.er-api.com` (with Yahoo Finance fallback), and expose admin-only `POST /api/fx-rates` and `POST /api/fx-rates/refresh`. Both **Insights** and **Transactions** SHALL provide a **Refresh FX** button triggering live rate updates and re-rendering the active pane.

#### Scenario: Admin refreshes FX from Transactions pane
- **GIVEN** an authenticated admin clicks **Refresh FX** on **Transactions**
- **WHEN** `POST /api/fx-rates/refresh` succeeds
- **THEN** updated rates are saved, a toast reports the refresh count and source, and the Transactions view re-renders

### Requirement: Portfolio Holdings Import and Hourly Market Refresh
The system SHALL store per-user holdings in `portfolio_holdings` (`GET /api/indmoney/portfolio`), strictly isolated by `user_id`, returning `current_value_base`, `invested_amount_base`, and `pnl_base` converted to base currency using current `fx_rates`, plus `in_stocks_total`, `mf_total`, `us_total_base`, and `crypto_total`. Owners SHALL be able to edit or delete individual holdings via `PUT /api/indmoney/holdings/{id}` and `DELETE /api/indmoney/holdings/{id}` (`404` for cross-user access; clears cached `security_id` when switching between mutual funds and stocks/crypto). Daily portfolio breakdowns (including `crypto_value_base`) SHALL be persisted in `portfolio_daily_snapshots` and exposed via `GET /api/indmoney/history?days=30` for the **Table / Graph** toggle on **Insights**. Users SHALL be able to import via one-time token API sync (`POST /api/indmoney/sync`; token MUST never be persisted or logged) or unified LLM paste (`POST /api/indmoney/import-text` for `indstocks`, `indmoney_us`, `mutual_funds`, and `crypto`). The scheduler SHALL refresh live prices hourly via Yahoo Finance (with search fallback, crypto `{SYM}-{CUR}` pairs, and cached ticker) and MFAPI/AMFI (`POST /api/indmoney/refresh-prices` for manual refresh).

#### Scenario: Separate allocation for IN stocks, US stocks, and Mutual Funds
- **GIVEN** a user has holdings across `indstocks`, `indmoney_us`, and `mutual_funds`
- **WHEN** the **Portfolio & Net Worth** summary card renders on **Insights**
- **THEN** allocation buckets are computed directly from `holding.source` so Mutual Funds are displayed separately from IN stocks

### Requirement: Fixed and Recurring Deposit (FD / RD) Tracking
The system SHALL persist per-user deposits in `deposits` and expose `GET/POST /api/deposits`, `PUT /api/deposits/{id}`, and `DELETE /api/deposits/{id}`. Every endpoint MUST isolate rows strictly by `user_id` (`404` on cross-user access). Valuation SHALL compute accrued interest, current value, maturity value, tenure progress, and status using the configured compounding schedule (`quarterly` default; supports `monthly`, `half_yearly`, `yearly`, `simple`).

#### Scenario: Cross-user deposit access denied
- **GIVEN** User 1 creates an FD via `POST /api/deposits`
- **WHEN** User 2 calls `GET /api/deposits`, `PUT /api/deposits/{id}`, or `DELETE /api/deposits/{id}`
- **THEN** User 2 sees `count: 0` on list and receives HTTP `404` on update or delete
