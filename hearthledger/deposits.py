"""Fixed Deposit (FD) and Recurring Deposit (RD) tracking and valuation."""

from __future__ import annotations

import calendar
from datetime import date
from typing import Any

from .bookkeeping import convert_to_base, get_fx_rates
from .db import Database, utc_now

VALID_TYPES = ("fd", "rd")
VALID_COMPOUNDING = {
    "monthly": 12,
    "quarterly": 4,
    "half_yearly": 2,
    "yearly": 1,
    "simple": 0,
}


def _parse_iso_date(raw: Any, field_name: str) -> date:
    s = str(raw or "").strip()
    try:
        return date.fromisoformat(s)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a valid YYYY-MM-DD date") from exc


def _add_months(d: date, months: int) -> date:
    total = (d.month - 1) + months
    year = d.year + total // 12
    month = (total % 12) + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _compound(principal: float, annual_rate_pct: float, n_per_year: int, years: float) -> float:
    if years <= 0 or annual_rate_pct <= 0:
        return principal
    r = annual_rate_pct / 100.0
    if n_per_year <= 0:
        return principal * (1.0 + r * years)
    return principal * ((1.0 + r / n_per_year) ** (n_per_year * years))


def _rd_installment_dates(start: date, maturity: date) -> list[date]:
    dates: list[date] = []
    idx = 0
    while True:
        dt = _add_months(start, idx)
        if dt >= maturity and dates:
            break
        dates.append(dt)
        idx += 1
        if idx > 600:  # 50-year safety cap
            break
    return dates


def compute_deposit_valuation(row: dict[str, Any], as_of: date | None = None) -> dict[str, Any]:
    """Enrich a raw deposit row with accrued value, maturity value, progress, and status."""
    today = as_of or date.today()
    dep_type = str(row.get("deposit_type") or "fd").lower()
    principal = float(row.get("principal") or 0.0)
    rate = float(row.get("interest_rate") or 0.0)
    comp = str(row.get("compounding") or "quarterly").lower()
    n_per_year = VALID_COMPOUNDING.get(comp, 4)

    start_d = date.fromisoformat(str(row["start_date"]))
    mat_d = date.fromisoformat(str(row["maturity_date"]))
    total_days = max(1, (mat_d - start_d).days)
    elapsed_days = max(0, min(total_days, (today - start_d).days))
    days_to_mat = (mat_d - today).days
    progress_pct = round((elapsed_days / total_days) * 100.0, 1)

    if today < start_d:
        status = "upcoming"
    elif today >= mat_d:
        status = "matured"
    else:
        status = "active"

    if dep_type == "rd":
        sched = _rd_installment_dates(start_d, mat_d)
        installments_total = len(sched)
        total_principal = principal * installments_total
        eff_today = min(today, mat_d)
        paid_dates = [d for d in sched if d <= eff_today]
        installments_paid = len(paid_dates)
        invested_amount = principal * installments_paid
        current_value = sum(
            _compound(principal, rate, n_per_year, max(0.0, (eff_today - d).days / 365.0))
            for d in paid_dates
        )
        maturity_value = sum(
            _compound(principal, rate, n_per_year, max(0.0, (mat_d - d).days / 365.0))
            for d in sched
        )
    else:
        installments_total = 1
        installments_paid = 1 if today >= start_d else 0
        total_principal = principal
        invested_amount = principal
        current_value = _compound(principal, rate, n_per_year, elapsed_days / 365.0)
        maturity_value = _compound(principal, rate, n_per_year, total_days / 365.0)

    accrued_interest = current_value - invested_amount
    expected_interest = maturity_value - total_principal

    out = dict(row)
    out.update(
        {
            "deposit_type": dep_type,
            "compounding": comp if comp in VALID_COMPOUNDING else "quarterly",
            "auto_renew": bool(row.get("auto_renew")),
            "total_principal": round(total_principal, 2),
            "invested_amount": round(invested_amount, 2),
            "current_value": round(current_value, 2),
            "accrued_interest": round(accrued_interest, 2),
            "maturity_value": round(maturity_value, 2),
            "expected_interest": round(expected_interest, 2),
            "installments_paid": installments_paid,
            "installments_total": installments_total,
            "days_to_maturity": days_to_mat,
            "progress_pct": progress_pct,
            "status": status,
        }
    )
    return out


def _validate_deposit_payload(payload: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    dep_type = str(payload.get("deposit_type", existing["deposit_type"] if existing else "fd")).strip().lower()
    if dep_type not in VALID_TYPES:
        raise ValueError("deposit_type must be 'fd' or 'rd'")

    bank_name = str(payload.get("bank_name", existing["bank_name"] if existing else "")).strip()
    if not bank_name:
        raise ValueError("bank_name is required")

    label = str(payload.get("label", existing["label"] if existing else "")).strip()

    try:
        principal = float(payload.get("principal", existing["principal"] if existing else 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("principal must be a number") from exc
    if principal <= 0:
        raise ValueError("principal must be greater than 0")

    try:
        interest_rate = float(payload.get("interest_rate", existing["interest_rate"] if existing else 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("interest_rate must be a number") from exc
    if interest_rate < 0 or interest_rate > 50:
        raise ValueError("interest_rate must be between 0 and 50")

    compounding = str(payload.get("compounding", existing["compounding"] if existing else "quarterly")).strip().lower()
    if compounding not in VALID_COMPOUNDING:
        raise ValueError(f"compounding must be one of: {', '.join(VALID_COMPOUNDING)}")

    start_d = _parse_iso_date(payload.get("start_date", existing["start_date"] if existing else ""), "start_date")
    mat_d = _parse_iso_date(payload.get("maturity_date", existing["maturity_date"] if existing else ""), "maturity_date")
    if mat_d <= start_d:
        raise ValueError("maturity_date must be after start_date")

    currency = str(payload.get("currency", existing["currency"] if existing else "INR")).strip().upper() or "INR"
    if len(currency) > 6:
        raise ValueError("currency code is invalid")

    auto_renew_raw = payload.get("auto_renew", bool(existing["auto_renew"]) if existing else False)
    auto_renew = 1 if bool(auto_renew_raw) else 0
    notes = str(payload.get("notes", existing["notes"] if existing else "")).strip()

    return {
        "deposit_type": dep_type,
        "bank_name": bank_name,
        "label": label,
        "principal": round(principal, 2),
        "interest_rate": round(interest_rate, 4),
        "compounding": compounding,
        "start_date": start_d.isoformat(),
        "maturity_date": mat_d.isoformat(),
        "currency": currency,
        "auto_renew": auto_renew,
        "notes": notes,
    }


def list_deposits(
    db: Database,
    user_id: int,
    base_currency: str = "INR",
    as_of: date | None = None,
) -> dict[str, Any]:
    rates = get_fx_rates(db, base_currency)
    with db.read() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM deposits WHERE user_id = ? ORDER BY maturity_date ASC, id ASC",
                (user_id,),
            ).fetchall()
        ]
    deposits: list[dict[str, Any]] = []
    total_invested = 0.0
    total_current = 0.0
    total_maturity = 0.0
    fd_total_current = 0.0
    rd_total_current = 0.0
    fd_count = 0
    rd_count = 0
    matured_count = 0

    for raw in rows:
        item = compute_deposit_valuation(raw, as_of=as_of)
        cur = str(item["currency"] or base_currency).upper()
        inv_b = convert_to_base(float(item["invested_amount"]), cur, rates, base_currency)
        cur_b = convert_to_base(float(item["current_value"]), cur, rates, base_currency)
        mat_b = convert_to_base(float(item["maturity_value"]), cur, rates, base_currency)
        item["invested_amount_base"] = round(inv_b, 2)
        item["current_value_base"] = round(cur_b, 2)
        item["maturity_value_base"] = round(mat_b, 2)
        total_invested += inv_b
        total_current += cur_b
        total_maturity += mat_b
        if item["deposit_type"] == "rd":
            rd_count += 1
            rd_total_current += cur_b
        else:
            fd_count += 1
            fd_total_current += cur_b
        if item["status"] == "matured":
            matured_count += 1
        deposits.append(item)

    return {
        "base_currency": base_currency,
        "count": len(deposits),
        "fd_count": fd_count,
        "rd_count": rd_count,
        "matured_count": matured_count,
        "total_invested": round(total_invested, 2),
        "total_current": round(total_current, 2),
        "total_accrued_interest": round(total_current - total_invested, 2),
        "total_maturity_value": round(total_maturity, 2),
        "fd_total_current": round(fd_total_current, 2),
        "rd_total_current": round(rd_total_current, 2),
        "deposits": deposits,
    }


def create_deposit(db: Database, user_id: int, payload: dict[str, Any], default_currency: str = "INR") -> dict[str, Any]:
    merged = dict(payload)
    if not str(merged.get("currency") or "").strip():
        merged["currency"] = default_currency
    clean = _validate_deposit_payload(merged)
    now = utc_now()
    with db.write() as conn:
        cur = conn.execute(
            """
            INSERT INTO deposits(
                user_id, deposit_type, bank_name, label, principal, interest_rate,
                compounding, start_date, maturity_date, currency, auto_renew, notes,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                clean["deposit_type"],
                clean["bank_name"],
                clean["label"],
                clean["principal"],
                clean["interest_rate"],
                clean["compounding"],
                clean["start_date"],
                clean["maturity_date"],
                clean["currency"],
                clean["auto_renew"],
                clean["notes"],
                now,
                now,
            ),
        )
        new_id = int(cur.lastrowid)
        row = dict(conn.execute("SELECT * FROM deposits WHERE id = ?", (new_id,)).fetchone())
    return compute_deposit_valuation(row)


def update_deposit(db: Database, user_id: int, deposit_id: int, payload: dict[str, Any]) -> dict[str, Any] | None:
    with db.read() as conn:
        row = conn.execute("SELECT * FROM deposits WHERE id = ? AND user_id = ?", (deposit_id, user_id)).fetchone()
        if not row:
            return None
        existing = dict(row)
    clean = _validate_deposit_payload(payload, existing=existing)
    now = utc_now()
    with db.write() as conn:
        conn.execute(
            """
            UPDATE deposits SET
                deposit_type = ?, bank_name = ?, label = ?, principal = ?, interest_rate = ?,
                compounding = ?, start_date = ?, maturity_date = ?, currency = ?, auto_renew = ?,
                notes = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                clean["deposit_type"],
                clean["bank_name"],
                clean["label"],
                clean["principal"],
                clean["interest_rate"],
                clean["compounding"],
                clean["start_date"],
                clean["maturity_date"],
                clean["currency"],
                clean["auto_renew"],
                clean["notes"],
                now,
                deposit_id,
                user_id,
            ),
        )
        updated = dict(conn.execute("SELECT * FROM deposits WHERE id = ? AND user_id = ?", (deposit_id, user_id)).fetchone())
    return compute_deposit_valuation(updated)


def delete_deposit(db: Database, user_id: int, deposit_id: int) -> bool:
    with db.write() as conn:
        cur = conn.execute("DELETE FROM deposits WHERE id = ? AND user_id = ?", (deposit_id, user_id))
        return cur.rowcount > 0
