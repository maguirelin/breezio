# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""Leave balances and year-to-date pay for one employee.

Leave balance, per leave type, in hours:

    carry over  = carried-over and adjusted hours, plus everything accrued less
                  taken before this financial year
    year to date = accrued less taken in locked pay runs this financial year,
                  plus adjustments dated this year
    total        = carry over + year to date

Only locked pay runs (finalised, posted, paid) count: a draft can still change.

Year-to-date pay adds the employee's opening pay history (months before they
were paid here) to their locked payslips in the financial year.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from breezio_au_payroll.models import LeaveAdjustment, PayHistory, PayItem, PayRun, Payslip
from breezio_au_payroll.payrun import LOCKED, fy_start

ZERO = Decimal("0")
ACCRUING = ("annual", "personal")
PLACES = Decimal("0.001")


async def leave_balances(session: AsyncSession, employee_id, as_of: date) -> dict[str, dict]:
    start = fy_start(as_of)
    slips = (await session.execute(
        select(Payslip, PayRun.payment_date).join(PayRun, PayRun.id == Payslip.pay_run_id).where(
            Payslip.employee_id == employee_id, PayRun.status.in_(LOCKED),
            PayRun.payment_date <= as_of))).all()
    adjustments = list((await session.execute(
        select(LeaveAdjustment).where(LeaveAdjustment.employee_id == employee_id,
                                      LeaveAdjustment.effective_date <= as_of))).scalars())
    out = {}
    for kind in ACCRUING:
        carry = ytd = ZERO
        for slip, paid in slips:
            accrued = Decimal(slip_leave_hours(slip, kind, "accrued"))
            taken = Decimal(slip_leave_hours(slip, kind, "taken"))
            if paid >= start:
                ytd += accrued - taken
            else:
                carry += accrued - taken
        for adj in adjustments:
            if adj.leave_type != kind:
                continue
            if adj.kind == "carry_over" or adj.effective_date < start:
                carry += Decimal(adj.hours)
            else:
                ytd += Decimal(adj.hours)
        out[kind] = {"carry_over": carry.quantize(PLACES), "year_to_date": ytd.quantize(PLACES),
                     "total": (carry + ytd).quantize(PLACES)}
    return out


def slip_leave_hours(slip: Payslip, kind: str, what: str) -> Decimal:
    """The payslip's accrued or taken hours for one leave type, named field by field."""
    if kind == "annual":
        value = slip.annual_leave_hours if what == "accrued" else slip.annual_leave_taken
    else:
        value = slip.personal_leave_hours if what == "accrued" else slip.personal_leave_taken
    return Decimal(value or 0)


async def year_to_date(session: AsyncSession, employee_id, as_of: date, *,
                       exclude_run_id=None) -> dict[str, Decimal]:
    """Gross, PAYG, net and super guarantee paid this financial year up to `as_of`."""
    start = fy_start(as_of)
    stmt = (select(Payslip).join(PayRun, PayRun.id == Payslip.pay_run_id).where(
        Payslip.employee_id == employee_id, PayRun.status.in_(LOCKED),
        PayRun.payment_date >= start, PayRun.payment_date <= as_of))
    if exclude_run_id is not None:
        stmt = stmt.where(PayRun.id != exclude_run_id)
    totals = {"gross": ZERO, "payg": ZERO, "net": ZERO, "super_guarantee": ZERO}
    for slip in (await session.execute(stmt)).scalars():
        totals["gross"] += Decimal(slip.gross or 0)
        totals["payg"] += Decimal(slip.payg or 0)
        totals["net"] += Decimal(slip.net or 0)
        totals["super_guarantee"] += Decimal(slip.super_guarantee or 0)
    history = (await session.execute(
        select(PayHistory, PayItem).join(PayItem, PayItem.id == PayHistory.pay_item_id).where(
            PayHistory.employee_id == employee_id, PayHistory.month >= start,
            PayHistory.month <= as_of))).all()
    for row, item in history:
        amount = Decimal(row.amount or 0)
        if item.kind == "wage":
            totals["gross"] += amount
        elif item.kind == "tax":
            totals["payg"] += amount
        elif item.kind == "super" and item.super_type == "sg":
            totals["super_guarantee"] += amount
    return totals
