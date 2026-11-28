# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""Pay runs: create, recalculate, finalise.

A draft run is recalculated in full after every change, with whatever tax table
covers its payment date, verified or not, so the figures are always current and
any problem shows on the payslip it belongs to. Finalising recalculates once
more with `require_verified=True` and then locks the run: a finalised payslip is
never changed, and a correction is a new pay run.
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
from breezio_au_payroll.models import Employee, PayRun, Payslip, PayslipLine

CENT = Decimal("0.01")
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
    return TaxProfile(residency=e.residency, tax_free_threshold=e.tax_free_threshold,
                      medicare_variation=e.medicare_variation, tfn_status=e.tfn_status,
                      study_loan=e.study_loan)


def snapshot_of(e: Employee) -> dict:
    """What a payslip records about the employee. Never the TFN or account number."""
    return {"name": e.display_name, "employment_basis": e.employment_basis,
            "pay_frequency": e.pay_frequency, "residency": e.residency,
            "tax_free_threshold": e.tax_free_threshold, "medicare_variation": e.medicare_variation,
            "tfn_status": e.tfn_status, "study_loan": e.study_loan,
            "rate_unit": e.rate_unit, "pay_rate": str(e.pay_rate or 0),
            "award_code": e.award_code, "classification": e.classification,
            "super_fund_usi": e.super_fund_usi, "super_member_number": e.super_member_number,
            "bank_bsb": e.bank_bsb, "bank_account_last3": e.bank_account_last3,
            "bank_account_name": e.bank_account_name}


def default_lines(e: Employee, period: str) -> list[dict]:
    """Ordinary pay for one period from the employee's rate."""
    weeks = WEEKS_IN_PERIOD[period]
    hours = (Decimal(e.ordinary_hours_per_week or 0) * weeks).quantize(Decimal("0.01"))
    rate = Decimal(e.pay_rate or 0)
    if e.rate_unit == "annual":
        amount, line_rate = _cents(rate / PERIODS_PER_YEAR[period]), Decimal("0")
    else:
        amount, line_rate = _cents(hours * rate), rate
    return [{"code": "ORD", "name": "Ordinary hours", "category": "gross", "hours": hours,
             "rate": line_rate, "amount": amount, "taxable": True, "is_ote": True, "gl_account": ""}]


def cap_period_start(payment_date: date, table: TaxTable) -> date:
    """The first day of the quarter (to 30 June 2026) or financial year (from 1 July
    2026) whose qualifying earnings count toward the super cap."""
    if table.base_period == "year":
        return date(payment_date.year if payment_date.month >= 7 else payment_date.year - 1, 7, 1)
    first_month = ((payment_date.month - 1) // 3) * 3 + 1
    return date(payment_date.year, first_month, 1)


async def ote_to_date(session: AsyncSession, company_id, employee_id, run: PayRun,
                      table: TaxTable) -> Decimal:
    """Qualifying earnings already paid to this employee in the cap period, by
    other locked pay runs dated up to this one's payment date."""
    start = cap_period_start(run.payment_date, table)
    rows = (await session.execute(
        select(Payslip.ote).join(PayRun, PayRun.id == Payslip.pay_run_id).where(
            Payslip.company_id == company_id, Payslip.employee_id == employee_id,
            PayRun.id != run.id, PayRun.status.in_(LOCKED),
            PayRun.payment_date >= start, PayRun.payment_date <= run.payment_date))).scalars()
    return sum((Decimal(v or 0) for v in rows), Decimal("0"))


async def lines_of(session: AsyncSession, slip: Payslip) -> list[PayslipLine]:
    return list((await session.execute(
        select(PayslipLine).where(PayslipLine.payslip_id == slip.id)
        .order_by(PayslipLine.position, PayslipLine.code))).scalars())


async def recalculate(session: AsyncSession, run: PayRun, slip: Payslip, tables: list[TaxTable], *,
                      require_verified: bool) -> None:
    """Work the payslip out again from its lines. A problem is stored on the
    payslip (draft) or raised (finalising)."""
    employee = await session.get(Employee, slip.employee_id)
    lines = await lines_of(session, slip)
    try:
        table = table_for(run.payment_date, tables, require_verified=require_verified)
        result = pay_calc.calculate(
            [pay_calc.PayLine(l.code, l.category, Decimal(l.amount), l.taxable, l.is_ote,
                              Decimal(l.hours or 0)) for l in lines],
            period=run.period, profile=profile_of(employee),
            employment_basis=employee.employment_basis, table=table,
            ote_to_date=await ote_to_date(session, run.company_id, slip.employee_id, run, table))
    except (TableError, ValueError) as exc:
        if require_verified:
            raise PayRunError(409, f"{employee.display_name}: {exc}") from None
        _zero(slip)
        slip.error = str(exc)
        return
    run.table_year, run.table_status = table.financial_year, table.status
    other_sacrifice = sum((Decimal(l.amount) for l in lines if l.category == "salary_sacrifice_other"),
                          Decimal("0"))
    slip.gross, slip.taxable_gross, slip.payg = result.gross, result.taxable_gross, result.payg
    slip.deductions, slip.net = result.deductions, result.net
    slip.salary_sacrifice_super, slip.salary_sacrifice_other = result.salary_sacrifice_super, _cents(other_sacrifice)
    slip.ote = _cents(sum((Decimal(l.amount) for l in lines
                           if l.is_ote and l.category not in ("deduction", "salary_sacrifice_super",
                                                              "salary_sacrifice_other")), Decimal("0")))
    slip.super_guarantee = result.super_guarantee.guarantee
    slip.annual_leave_hours, slip.personal_leave_hours = result.leave.annual_hours, result.leave.personal_hours
    slip.error, slip.warnings = "", list(result.warnings)


def _zero(slip: Payslip) -> None:
    for field in ("gross", "taxable_gross", "payg", "deductions", "salary_sacrifice_super",
                  "salary_sacrifice_other", "net", "ote", "super_guarantee",
                  "annual_leave_hours", "personal_leave_hours"):
        setattr(slip, field, Decimal("0"))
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
        for position, line in enumerate(default_lines(e, period)):
            session.add(PayslipLine(company_id=company_id, payslip_id=slip.id, position=position, **line))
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
