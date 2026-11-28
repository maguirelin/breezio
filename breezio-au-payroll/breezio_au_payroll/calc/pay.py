# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""One employee's pay for one period: gross to net.

Lines are earnings, allowances and deductions. Taxable lines form the PAYG
base; pre-tax salary sacrifice reduces it; OTE lines form the super base;
deductions come out of net after tax.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from breezio_au_payroll.calc import leave, payg, superannuation
from breezio_au_payroll.calc.tables import TaxTable

CENT = Decimal("0.01")
PRE_TAX = {"salary_sacrifice_super", "salary_sacrifice_other"}


@dataclass(frozen=True)
class PayLine:
    code: str
    category: str                 # a models.PAY_ITEM_CATEGORIES key
    amount: Decimal               # positive; deductions and sacrifice are positive amounts taken
    taxable: bool = True
    is_ote: bool = True
    hours: Decimal = Decimal("0")  # ordinary hours, for leave accrual


@dataclass(frozen=True)
class PayResult:
    gross: Decimal
    taxable_gross: Decimal
    payg: Decimal
    deductions: Decimal
    net: Decimal
    super_guarantee: superannuation.SuperResult
    salary_sacrifice_super: Decimal
    leave: leave.LeaveAccrual
    table_year: str
    table_status: str
    warnings: list[str] = field(default_factory=list)


def _cents(value: Decimal) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def calculate(lines: list[PayLine], *, period: str, profile: payg.TaxProfile,
              employment_basis: str, table: TaxTable,
              ote_quarter_to_date: Decimal = Decimal("0")) -> PayResult:
    earnings = [l for l in lines if l.category not in PRE_TAX | {"deduction"}]
    gross = _cents(sum((l.amount for l in earnings), Decimal("0")))
    sacrifice = _cents(sum((l.amount for l in lines if l.category in PRE_TAX), Decimal("0")))
    sacrifice_super = _cents(sum((l.amount for l in lines
                                  if l.category == "salary_sacrifice_super"), Decimal("0")))
    taxable = _cents(sum((l.amount for l in earnings if l.taxable), Decimal("0")) - sacrifice)
    if taxable < 0:
        raise ValueError("salary sacrifice is larger than taxable earnings")
    tax = payg.withholding(taxable, period, profile, table)
    deductions = _cents(sum((l.amount for l in lines if l.category == "deduction"), Decimal("0")))
    net = gross - sacrifice - tax - deductions
    if net < 0:
        raise ValueError("deductions are larger than pay after tax")
    ote = sum((l.amount for l in earnings if l.is_ote), Decimal("0"))
    sg = superannuation.guarantee(ote, table, ote_quarter_to_date=ote_quarter_to_date)
    hours = sum((l.hours for l in earnings if l.is_ote), Decimal("0"))
    warnings = []
    if not table.verified:
        warnings.append(f"Calculated with the FY{table.financial_year} table, which is "
                        f"{table.status}. This is a preview only.")
    if not sg.cap_known:
        warnings.append("No maximum contribution base is set for this year, so super is uncapped.")
    return PayResult(gross, taxable, tax, deductions, _cents(net), sg, sacrifice_super,
                     leave.accrue(hours, employment_basis), table.financial_year,
                     table.status, warnings)
