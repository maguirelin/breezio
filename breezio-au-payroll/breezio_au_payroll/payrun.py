# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""Pay runs: create, recalculate, finalise.

A draft run is recalculated in full after every change, with whatever tax table
covers its payment date, verified or not, so the figures are always current and
any problem shows on the payslip it belongs to. Finalising recalculates once
more with `require_verified=True` and then locks the run: a finalised payslip is
never changed, and a correction is a new pay run.

Each employee's payslip starts from their standard pay: the automatic base
line (salary or hourly, from the employee's pay basis) and every allocated pay
item with a standard amount, hours or percentage. For a salaried employee the
base line shrinks by the hours of leave (paid or unpaid) on the payslip, so
paid leave moves pay from "Base Salary" to the leave line and leave without
pay reduces it.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from breezio_au_payroll.calc import pay as pay_calc
from breezio_au_payroll.calc.payg import PERIODS, TaxProfile
from breezio_au_payroll.calc.tables import TableError, TaxTable, table_for
from breezio_au_payroll.defaults import BASE_HOURLY, BASE_SALARY, ensure_default_items
from breezio_au_payroll.models import (
    Employee, EmployeePayItem, PayHistory, PayItem, PayRun, Payslip, PayslipLine,
)

CENT = Decimal("0.01")
ZERO = Decimal("0")
WEEKS_IN_PERIOD = {"weekly": Decimal(1), "fortnightly": Decimal(2),
                   "monthly": Decimal(52) / Decimal(12), "quarterly": Decimal(13)}
PERIODS_PER_YEAR = {"weekly": 52, "fortnightly": 26, "monthly": 12, "quarterly": 4}
LOCKED = ("finalised", "posted", "paid")


class PayRunError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _cents(value) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def profile_of(e: Employee) -> TaxProfile:
    return TaxProfile(
        residency=e.residency, tax_free_threshold=e.tax_free_threshold,
        medicare_variation=e.medicare_variation, tfn_status=e.tfn_status, study_loan=e.study_loan,
        variation_rate=(Decimal(e.withholding_variation_rate)
                        if e.withholding_variation_rate is not None else None),
        tax_offsets_annual=Decimal(e.tax_offsets_annual or 0),
        extra_tax=Decimal(e.extra_tax_per_pay or 0))


def age_on(born: date | None, on: date) -> int | None:
    if born is None:
        return None
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def hourly_rate(e: Employee) -> Decimal:
    """The employee's hourly rate; for a salary, annual / (weekly hours x 52)."""
    rate = Decimal(e.pay_rate or 0)
    if e.rate_unit != "annual":
        return rate
    hours = Decimal(e.ordinary_hours_per_week or 0)
    return (rate / (hours * 52)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) if hours else ZERO


def hours_per_pay(e: Employee, period: str) -> Decimal:
    return (Decimal(e.ordinary_hours_per_week or 0) * WEEKS_IN_PERIOD[period]).quantize(CENT)


def snapshot_of(e: Employee) -> dict:
    """What a payslip records about the employee. Never the TFN or account number."""
    return {"name": e.display_name, "employment_basis": e.employment_basis,
            "employment_category": e.employment_category, "pay_frequency": e.pay_frequency,
            "residency": e.residency, "tax_free_threshold": e.tax_free_threshold,
            "medicare_variation": e.medicare_variation, "tfn_status": e.tfn_status,
            "study_loan": e.study_loan, "rate_unit": e.rate_unit, "pay_rate": str(e.pay_rate or 0),
            "hourly_rate": str(hourly_rate(e)), "award_code": e.award_code,
            "classification": e.classification, "super_fund_usi": e.super_fund_usi,
            "super_member_number": e.super_member_number, "bank_bsb": e.bank_bsb,
            "bank_account_last3": e.bank_account_last3, "bank_account_name": e.bank_account_name,
            "payslip_delivery": e.payslip_delivery, "payslip_email": e.payslip_email}


def line_from_item(item: PayItem, e: Employee, period: str, *, hours=ZERO, amount=ZERO,
                   percent=ZERO, position: int = 0) -> dict:
    """A payslip line for `item`. Hourly items with hours and no amount are paid at
    the employee's hourly rate times the item's multiplier."""
    hours, amount, percent = Decimal(hours or 0), Decimal(amount or 0), Decimal(percent or 0)
    if item.calc_method == "percent" and not percent:
        percent = Decimal(item.default_percent or 0)
    if not amount and not percent and item.kind != "wage":
        amount = Decimal(item.default_amount or 0)
    rate = ZERO
    if item.kind == "wage" and item.wage_basis == "hourly":
        rate = (hourly_rate(e) * Decimal(item.rate_multiplier or 1)).quantize(Decimal("0.0001"))
        if hours and not amount:
            amount = _cents(hours * rate)
    if item.leave_type == "lwop":
        amount = ZERO        # recorded as hours: a salary shrinks, an hourly employee is not paid
    return {"code": item.code, "name": item.payslip_name or item.name, "category": item.category,
            "hours": hours,
            "rate": rate, "amount": _cents(amount), "taxable": item.taxable, "is_ote": item.is_ote,
            "gl_account": item.gl_account or "", "pay_item_id": item.id, "kind": item.kind,
            "leave_type": item.leave_type or "", "super_type": item.super_type or "",
            "percent": percent, "liability_account": item.liability_account or "",
            "position": position}


async def standard_lines(session: AsyncSession, company_id, e: Employee, period: str) -> list[dict]:
    """The employee's standard pay for one period."""
    items = await ensure_default_items(session, company_id)
    base_item = items[BASE_SALARY if e.rate_unit == "annual" else BASE_HOURLY]
    hours = hours_per_pay(e, period)
    if e.rate_unit == "annual":
        base = line_from_item(base_item, e, period, hours=hours,
                              amount=Decimal(e.pay_rate or 0) / PERIODS_PER_YEAR[period])
        base["auto"] = True
    else:
        base = line_from_item(base_item, e, period, hours=hours)
    if e.wage_gl_account and not base["gl_account"]:
        base["gl_account"] = e.wage_gl_account
    lines = [base]
    allocations = (await session.execute(
        select(EmployeePayItem, PayItem).join(PayItem, PayItem.id == EmployeePayItem.pay_item_id)
        .where(EmployeePayItem.employee_id == e.id, PayItem.archived_at.is_(None))
        .order_by(EmployeePayItem.position))).all()
    for alloc, item in allocations:
        if item.code in (BASE_SALARY, BASE_HOURLY) or item.kind == "tax" or item.super_type == "sg":
            continue
        if not (alloc.standard_hours or alloc.standard_amount or alloc.standard_percent):
            continue
        line = line_from_item(item, e, period, hours=alloc.standard_hours,
                              amount=alloc.standard_amount, percent=alloc.standard_percent,
                              position=len(lines))
        if item.kind == "wage" and e.wage_gl_account and not line["gl_account"]:
            line["gl_account"] = e.wage_gl_account
        lines.append(line)
    return lines


def default_lines(e: Employee, period: str) -> list[dict]:
    """Ordinary pay from the rate alone (kept for callers without a session)."""
    weeks = WEEKS_IN_PERIOD[period]
    hours = (Decimal(e.ordinary_hours_per_week or 0) * weeks).quantize(CENT)
    rate = Decimal(e.pay_rate or 0)
    if e.rate_unit == "annual":
        amount, line_rate = _cents(rate / PERIODS_PER_YEAR[period]), ZERO
    else:
        amount, line_rate = _cents(hours * rate), rate
    return [{"code": "ORD", "name": "Ordinary hours", "category": "gross", "hours": hours,
             "rate": line_rate, "amount": amount, "taxable": True, "is_ote": True, "gl_account": ""}]


def cap_period_start(payment_date: date, table: TaxTable) -> date:
    """The first day of the quarter (to 30 June 2026) or financial year (from 1 July
    2026) whose qualifying earnings count toward the super cap."""
    if table.base_period == "year":
        return fy_start(payment_date)
    first_month = ((payment_date.month - 1) // 3) * 3 + 1
    return date(payment_date.year, first_month, 1)


def fy_start(on: date) -> date:
    return date(on.year if on.month >= 7 else on.year - 1, 7, 1)


async def history_ote(session: AsyncSession, employee_id, start: date, end: date) -> Decimal:
    """Ordinary time earnings in the employee's opening pay history between two dates."""
    rows = (await session.execute(
        select(PayHistory.amount).join(PayItem, PayItem.id == PayHistory.pay_item_id).where(
            PayHistory.employee_id == employee_id, PayItem.kind == "wage", PayItem.is_ote.is_(True),
            PayHistory.month >= date(start.year, start.month, 1), PayHistory.month <= end))).scalars()
    return sum((Decimal(v or 0) for v in rows), ZERO)


async def ote_to_date(session: AsyncSession, company_id, employee_id, run: PayRun,
                      table: TaxTable) -> Decimal:
    """Qualifying earnings already paid to this employee in the cap period: other
    locked pay runs dated up to this one's payment date, plus opening pay history."""
    start = cap_period_start(run.payment_date, table)
    rows = (await session.execute(
        select(Payslip.ote).join(PayRun, PayRun.id == Payslip.pay_run_id).where(
            Payslip.company_id == company_id, Payslip.employee_id == employee_id,
            PayRun.id != run.id, PayRun.status.in_(LOCKED),
            PayRun.payment_date >= start, PayRun.payment_date <= run.payment_date))).scalars()
    paid = sum((Decimal(v or 0) for v in rows), ZERO)
    return paid + await history_ote(session, employee_id, start, run.payment_date)


async def lines_of(session: AsyncSession, slip: Payslip) -> list[PayslipLine]:
    return list((await session.execute(
        select(PayslipLine).where(PayslipLine.payslip_id == slip.id)
        .order_by(PayslipLine.position, PayslipLine.code))).scalars())


def _adjust_salary(employee: Employee, run: PayRun, lines: list[PayslipLine]) -> None:
    """A salaried employee's automatic base line pays the period's hours less any
    leave on the payslip; the leave lines pay those hours instead (or, for leave
    without pay, nothing)."""
    base = next((l for l in lines if l.auto), None)
    if base is None or employee.rate_unit != "annual":
        return
    leave_hours = sum((Decimal(l.hours or 0) for l in lines if l.leave_type and not l.auto), ZERO)
    full_hours = hours_per_pay(employee, run.period)
    full_amount = _cents(Decimal(employee.pay_rate or 0) / PERIODS_PER_YEAR[run.period])
    base.hours = max(full_hours - leave_hours, ZERO)
    base.amount = max(full_amount - _cents(leave_hours * hourly_rate(employee)), ZERO)
    base.rate = ZERO


async def recalculate(session: AsyncSession, run: PayRun, slip: Payslip, tables: list[TaxTable], *,
                      require_verified: bool) -> None:
    """Work the payslip out again from its lines. A problem is stored on the
    payslip (draft) or raised (finalising)."""
    employee = await session.get(Employee, slip.employee_id)
    lines = await lines_of(session, slip)
    _adjust_salary(employee, run, lines)
    try:
        table = table_for(run.payment_date, tables, require_verified=require_verified)
        result = pay_calc.calculate(
            [pay_calc.PayLine(l.code, l.category, Decimal(l.amount or 0), l.taxable, l.is_ote,
                              Decimal(l.hours or 0), kind=l.kind or "wage",
                              leave_type=l.leave_type or "", super_type=l.super_type or "",
                              percent=Decimal(l.percent or 0)) for l in lines],
            period=run.period, profile=profile_of(employee),
            employment_basis=employee.employment_basis, table=table,
            ote_to_date=await ote_to_date(session, run.company_id, slip.employee_id, run, table),
            age=age_on(employee.date_of_birth, run.payment_date))
    except (TableError, ValueError) as exc:
        if require_verified:
            raise PayRunError(409, f"{employee.display_name}: {exc}") from None
        _zero(slip)
        slip.error = str(exc)
        return
    for line, worked in zip(lines, result.lines):
        if line.percent:
            line.amount = worked.amount
    run.table_year, run.table_status = table.financial_year, table.status
    slip.gross, slip.taxable_gross, slip.payg = result.gross, result.taxable_gross, result.payg
    slip.deductions, slip.net = result.deductions, result.net
    slip.salary_sacrifice_super = result.salary_sacrifice_super
    slip.salary_sacrifice_other = result.salary_sacrifice_other
    slip.ote = result.ote
    slip.super_guarantee = result.super_guarantee.guarantee
    slip.employer_super_extra, slip.employer_expenses = result.employer_super_extra, result.employer_expenses
    slip.annual_leave_hours, slip.personal_leave_hours = result.leave.annual_hours, result.leave.personal_hours
    slip.annual_leave_taken = result.leave_taken.get("annual", ZERO)
    slip.personal_leave_taken = result.leave_taken.get("personal", ZERO)
    slip.error, slip.warnings = "", list(result.warnings)




def _zero(slip: Payslip) -> None:
    slip.gross = slip.taxable_gross = slip.payg = slip.deductions = ZERO
    slip.salary_sacrifice_super = slip.salary_sacrifice_other = slip.net = slip.ote = ZERO
    slip.super_guarantee = slip.employer_super_extra = slip.employer_expenses = ZERO
    slip.annual_leave_hours = slip.personal_leave_hours = ZERO
    slip.annual_leave_taken = slip.personal_leave_taken = ZERO
    slip.warnings = []


async def payslips_of(session: AsyncSession, run: PayRun) -> list[Payslip]:
    return list((await session.execute(
        select(Payslip).where(Payslip.pay_run_id == run.id))).scalars())


async def recalculate_run(session: AsyncSession, run: PayRun, tables, *, require_verified: bool) -> None:
    for slip in await payslips_of(session, run):
        await recalculate(session, run, slip, tables, require_verified=require_verified)


async def create(session: AsyncSession, company_id, *, period: str, period_start: date,
                 period_end: date, payment_date: date, employee_ids: list[str] | None,
                 tables) -> PayRun:
    if period not in PERIODS:
        raise PayRunError(422, f"period must be one of: {', '.join(PERIODS)}")
    if period_end < period_start:
        raise PayRunError(422, "the period ends before it starts")
    stmt = select(Employee).where(Employee.company_id == company_id, Employee.archived_at.is_(None))
    if employee_ids:
        ids = [uuid.UUID(str(i)) for i in employee_ids]
        stmt = stmt.where(Employee.id.in_(ids))
    else:
        stmt = stmt.where(Employee.pay_frequency == period)
    employees = list((await session.execute(stmt.order_by(Employee.last_name))).scalars())
    if employee_ids and len(employees) != len(set(employee_ids)):
        raise PayRunError(404, "One or more employees were not found")
    if not employees:
        raise PayRunError(422, f"No active employees are paid {period}")
    run = PayRun(company_id=company_id, period=period, period_start=period_start,
                 period_end=period_end, payment_date=payment_date, status="draft")
    session.add(run)
    await session.flush()
    for e in employees:
        slip = Payslip(company_id=company_id, pay_run_id=run.id, employee_id=e.id, snapshot=snapshot_of(e))
        session.add(slip)
        await session.flush()
        for position, line in enumerate(await standard_lines(session, company_id, e, period)):
            line["position"] = position
            session.add(PayslipLine(company_id=company_id, payslip_id=slip.id, **line))
    await session.flush()
    await recalculate_run(session, run, tables, require_verified=False)
    return run


async def finalise(session: AsyncSession, run: PayRun, tables) -> None:
    if run.status != "draft":
        raise PayRunError(409, f"This pay run is {run.status}; only a draft can be finalised")
    for slip in await payslips_of(session, run):
        slip.snapshot = snapshot_of(await session.get(Employee, slip.employee_id))
    await recalculate_run(session, run, tables, require_verified=True)
    run.status = "finalised"
    run.finalised_at = datetime.now(timezone.utc)
