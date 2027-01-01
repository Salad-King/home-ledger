# Release Notes

## Unreleased — 2027-01-01

### Local LLM & Email Pipeline
- **Removed LLM-as-a-Judge completely:** Deleted `hearthledger/judge.py` and extracted pure regex rule helpers (`verify_and_save_learned_rule`, `record_rule_hit`, `load_enabled_rules`) into `hearthledger/rules.py`. Removed Judge prompts, API routes (`/api/judge/status`, `/api/judge/settings`), UI panels, and Judge-driven auto-disabling of learned regex rules.
- **Switched default local fallback LLM to NuExtract3:** Updated `.env.example`, `docker-compose.yml`, and `hearthledger/config.py` to default to `NuExtract3-Q4_K_M.gguf` (text-only, ~2.78 GB, no `--mmproj` required).
  - Uses NuExtract3's native `# Template:` / `# Examples:` / `# Context:` prompt format with `chat_template_kwargs: {"enable_thinking": false}` and `temperature: 0`.
  - Automatically skips Python regex synthesis when running NuExtract3.
  - Reads `reasoning_content` fallback alongside `reasoning`.
- **Full timestamp consistency fix:** When an email body has a date without a clock time (e.g., delayed DBS alerts crossing midnight), `txn_date` now aligns with the email `Date` header's local calendar date alongside `txn_time` so `txn_date`, `txn_time`, and `txn_ts` never mix sources and sort chronologically.

### Transactions, Bookkeeping & Review
- **Stopped marking every credit as Income:** Added generic `credit` (`Credit (Non-Income)`) category type. Credits now default to `credit` unless explicit income signals (`salary`, `payroll`, `dividend`, `stipend`, `pension`, `bonus`, `interest credited`, `freelance`, `wages`) match.
- **Auto-flipping direction & generic defaults:** Changing `category_type` now updates `direction` and generic `category` via `TXN_TYPE_DEFAULTS` (e.g., `Income → Expense` flips `credit → debit` and changes `+` to `−`), while still allowing explicit manual `Debit (−)` / `Credit (+)` overrides.
- **Moved Review out of Email Log into Recent Transactions:**
  - Added a **Needs Review** filter pill with count badge to the Transactions tab.
  - Added a clean **Review / Edit** modal form (`PUT /api/transactions/{id}`) replacing raw JSON review editing, plus optional one-click saving as a sender few-shot example (admin-only).
  - Kept **Recent Email Processing Log** as a clean read-only log view.

### Operations, UX & Android
- **Admin 500-line Application Log Viewer:** Added thread-safe ring buffer (`hearthledger/log_buffer.py`), admin-only `GET /api/admin/logs?limit=500&level=&q=`, and a collapsible log viewer in Sync & Settings with level filter, search, refresh, and copy.
- **Click-only Month Navigation:** Replaced `<input type="month">` with `‹ Month Year › Today` stepper + 4×3 year/month grid popover. `Today` stays rendered and disabled on the current month to prevent layout shift.
- **Demo month-boundary fix:** Clamped `seed_demo_data` dates to the current month start and pinned test dashboard queries to the transaction's month so `just deploy` passes on the 1st of any month.
- **Android launcher updates (S24 Ultra):** Added proper `WindowInsetsCompat` padding (`systemBars` + `displayCutout` + `ime`) with a `#0f6e5b` status bar spacer to eliminate camera cutout clipping, injected narrow-screen CSS to lay out the topbar cleanly in two rows, and added adaptive vector launcher icons matching `web/icon.svg`.

### Tests
- Unit test suite expanded to **37 tests** (all passing).
