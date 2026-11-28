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

# code: field values
DEFAULT_PAY_ITEMS: dict[str, dict] = {
    BASE_SALARY: dict(name="Base Salary", kind="wage", wage_basis="salary", category="gross"),
    BASE_HOURLY: dict(name="Base Hourly", kind="wage", wage_basis="hourly", category="gross"),
    "OVERTIME_15": dict(name="Overtime (1.5x)", kind="wage", wage_basis="hourly", category="overtime",
                        rate_multiplier=1.5, is_ote=False),
    "ANNUAL_LEAVE": dict(name="Annual Leave Pay", kind="wage", wage_basis="hourly",
                         category="paid_leave", stp_subtype="O", leave_type="annual"),
    "PERSONAL_LEAVE": dict(name="Personal Leave Pay", kind="wage", wage_basis="hourly",
                           category="paid_leave", stp_subtype="O", leave_type="personal"),
    "LWOP": dict(name="Leave Without Pay", kind="wage", wage_basis="hourly", category="unpaid_leave",
                 leave_type="lwop", is_ote=False, taxable=False),
    "BONUS": dict(name="Bonus", kind="wage", wage_basis="salary", category="bonus"),
    "PAYG": dict(name="PAYG Withholding", kind="tax", category="gross", is_ote=False),
    "SG": dict(name="Superannuation Guarantee", kind="super", super_type="sg",
               category="resc", is_ote=False, taxable=False),
    "SALARY_SACRIFICE": dict(name="Salary Sacrifice (super)", kind="super",
                             super_type="salary_sacrifice", category="salary_sacrifice_super",
                             calc_method="fixed", is_ote=False, taxable=False),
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
