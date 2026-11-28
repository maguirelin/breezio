# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""The pay items every company starts with, created the first time they are needed.

BASE_SALARY and BASE_HOURLY are each employee's automatic base pay (which one
follows the employee's pay basis). The rest are allocated to new employees so
a pay run can offer them; a company can add its own and archive any of these.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from breezio_au_payroll.models import EmployeePayItem, PayItem

BASE_SALARY, BASE_HOURLY = "BASE_SALARY", "BASE_HOURLY"
# Worked out by the module for every employee: never archived, rules fixed.
SYSTEM_CODES = frozenset({BASE_SALARY, BASE_HOURLY, "PAYG", "SG"})

# code: field values. The typical Australian payroll set; companies add their own.
# "unassigned" (To be assigned) marks items whose STP category the company should
# confirm before lodging.
W = dict(kind="wage")
DEFAULT_PAY_ITEMS: dict[str, dict] = {
    # ── wages and salary ──
    "ADVANCE": dict(W, name="Advance", wage_basis="salary", category="not_reportable",
                    taxable=False, is_ote=False),
    "ANNUAL_LEAVE_LOADING": dict(W, name="Annual Leave Loading", wage_basis="hourly",
                                 category="unassigned"),
    "ANNUAL_LEAVE": dict(W, name="Annual Leave Pay", wage_basis="hourly", category="paid_leave",
                         stp_subtype="O", leave_type="annual"),
    "BACK_PAY": dict(W, name="Back Pay", wage_basis="hourly", category="unassigned"),
    BASE_HOURLY: dict(W, name="Base Hourly", wage_basis="hourly", category="gross"),
    BASE_SALARY: dict(W, name="Base Salary", wage_basis="salary", category="gross"),
    "BONUS": dict(W, name="Bonus", wage_basis="salary", category="bonus"),
    "CAR_ALLOWANCE": dict(W, name="Car Allowance", wage_basis="salary", category="allowance",
                          stp_subtype="RD", is_ote=False),
    "CDEP": dict(W, name="CDEP Payments", wage_basis="hourly", category="unassigned"),
    "CHRISTMAS_BONUS": dict(W, name="Christmas Bonus", wage_basis="salary", category="bonus"),
    "COMMISSION": dict(W, name="Commission", wage_basis="salary", category="bonus"),
    "LWOP": dict(W, name="Leave Without Pay", wage_basis="hourly", category="unpaid_leave",
                 leave_type="lwop", is_ote=False, taxable=False),
    "LONG_SERVICE_LEAVE": dict(W, name="Long Service Leave", wage_basis="hourly", category="unassigned"),
    "OVERTIME_15": dict(W, name="Overtime (1.5x)", wage_basis="hourly", category="overtime",
                        rate_multiplier=1.5, is_ote=False),
    "OVERTIME_20": dict(W, name="Overtime (2x)", wage_basis="hourly", category="overtime",
                        rate_multiplier=2, is_ote=False),
    "PERSONAL_LEAVE": dict(W, name="Personal Leave Pay", wage_basis="hourly", category="paid_leave",
                           stp_subtype="O", leave_type="personal"),
    "TRAVEL_ALLOWANCE": dict(W, name="Travel Allowance", wage_basis="salary", category="allowance",
                             stp_subtype="AD", is_ote=False),
    "UNUSED_ANNUAL_LEAVE": dict(W, name="Unused Annual Leave", wage_basis="hourly", category="gross",
                                is_ote=False),
    "UNUSED_LSL": dict(W, name="Unused Long Service Leave", wage_basis="hourly",
                       category="unassigned", is_ote=False),
    # ── superannuation ──
    "EMPLOYEE_ADDITIONAL": dict(name="Employee Additional", kind="super", super_type="employee_additional",
                                category="not_reportable", is_ote=False, taxable=False),
    "EMPLOYER_ADDITIONAL": dict(name="Employer Additional", kind="super", super_type="employer_additional",
                                category="unassigned", is_ote=False, taxable=False),
    "PRODUCTIVITY_SUPER": dict(name="Productivity Superannuation", kind="super", super_type="productivity",
                               category="unassigned", is_ote=False, taxable=False),
    "REDUNDANCY_SUPER": dict(name="Redundancy Superannuation", kind="super", super_type="redundancy",
                             category="unassigned", is_ote=False, taxable=False),
    "SALARY_SACRIFICE": dict(name="Salary Sacrifice", kind="super", super_type="salary_sacrifice",
                             category="salary_sacrifice_super", is_ote=False, taxable=False),
    "SPOUSE_SUPER": dict(name="Spouse", kind="super", super_type="spouse", category="not_reportable",
                         is_ote=False, taxable=False),
    "SG": dict(name="Superannuation Guarantee", kind="super", super_type="sg",
               category="resc", is_ote=False, taxable=False),
    # ── deductions ──
    "ADVANCE_REPAYMENT": dict(name="Advance Repayment", kind="deduction", category="deduction",
                              calc_method="percent", is_ote=False, taxable=False),
    "EMPLOYEE_PURCHASE": dict(name="Employee Purchase", kind="deduction", category="deduction",
                              is_ote=False, taxable=False),
    "ONE_TIME_DEDUCTION": dict(name="One-Time Deduction", kind="deduction", category="deduction",
                               is_ote=False, taxable=False),
    "UNION_FEE": dict(name="Union Fee", kind="deduction", category="deduction",
                      is_ote=False, taxable=False),
    # ── expenses ──
    "WORKCOVER": dict(name="WorkCover", kind="expense", category="expense", calc_method="percent",
                      is_ote=False, taxable=False),
    # ── tax ──
    "PAYG": dict(name="PAYG Withholding", kind="tax", category="gross", is_ote=False),
}

# What a new employee is given, by pay basis (the screenshot's "allocated" items).
ALLOCATED = {
    "annual": [BASE_SALARY, "ANNUAL_LEAVE", "PERSONAL_LEAVE", "LWOP", "BONUS", "PAYG", "SG"],
    "hour": [BASE_HOURLY, "OVERTIME_15", "ANNUAL_LEAVE", "PERSONAL_LEAVE", "LWOP", "PAYG", "SG"],
}


async def ensure_default_items(session: AsyncSession, company_id) -> dict[str, PayItem]:
    """The company's pay items by code, creating any default that is missing."""
    items = {p.code: p for p in (await session.execute(
        select(PayItem).where(PayItem.company_id == company_id))).scalars()}
    for code, values in DEFAULT_PAY_ITEMS.items():
        if code not in items:
            item = PayItem(company_id=company_id, code=code, **values)
            session.add(item)
            items[code] = item
    await session.flush()
    return items


async def allocate_defaults(session: AsyncSession, company_id, employee) -> None:
    """Give a new employee the default items for their pay basis."""
    items = await ensure_default_items(session, company_id)
    for position, code in enumerate(ALLOCATED.get(employee.rate_unit, ALLOCATED["hour"])):
        session.add(EmployeePayItem(company_id=company_id, employee_id=employee.id,
                                    pay_item_id=items[code].id, position=position))
    await session.flush()
