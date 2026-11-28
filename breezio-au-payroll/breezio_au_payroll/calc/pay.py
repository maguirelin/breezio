# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""One employee's pay for one period: gross to net, plus the employer's costs.

Each line has a kind:

- wage: earnings. Base pay, overtime, allowances, bonuses and paid leave. A
  line with leave_type "lwop" (leave without pay) records hours only.
- deduction: taken from net pay after tax.
- super: salary sacrifice to super (pre-tax, from the employee), or employer
  additional super (on top of pay). The super guarantee itself is worked out
  here, not entered as a line.
- expense: an employer cost tied to pay (for example workers compensation):
  posted to the ledger, never taken from the employee.

A line with a percent works its amount out as that percentage of gross pay
(or of ordinary time earnings, for super).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal

from breezio_au_payroll.calc import leave, payg, superannuation
from breezio_au_payroll.calc.tables import TaxTable

CENT = Decimal("0.01")
ZERO = Decimal("0")
PRE_TAX = {"salary_sacrifice_super", "salary_sacrifice_other"}
# Super the employee pays from net pay after tax, and super the employer adds on top.
EMPLOYEE_SUPER_AFTER_TAX = {"employee_additional", "spouse"}
EMPLOYER_SUPER_EXTRA = {"employer_additional", "productivity", "redundancy"}
WEEKS_IN_PERIOD = {"weekly": Decimal(1), "fortnightly": Decimal(2),
                   "monthly": Decimal(52) / Decimal(12), "quarterly": Decimal(13)}
UNDER_18_HOURS = Decimal(30)


@dataclass(frozen=True)
class PayLine:
    code: str
    category: str                 # a models.PAY_ITEM_CATEGORIES key
    amount: Decimal               # positive; deductions and sacrifice are positive amounts taken
    taxable: bool = True
    is_ote: bool = True
    hours: Decimal = ZERO         # ordinary hours, for leave accrual
    kind: str = "wage"            # wage | deduction | super | expense
    leave_type: str = ""          # annual | personal | lwop, for leave paid or taken
    super_type: str = ""          # salary_sacrifice | employee_additional | spouse | employer_additional ...
    percent: Decimal = ZERO       # when set, amount = percent % of gross (OTE for super)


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
    salary_sacrifice_other: Decimal = ZERO
    ote: Decimal = ZERO
    employer_super_extra: Decimal = ZERO
    employer_expenses: Decimal = ZERO
    leave_taken: dict[str, Decimal] = field(default_factory=dict)
    lines: list[PayLine] = field(default_factory=list)   # with percent amounts worked out


def _cents(value) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def _sum(lines, test) -> Decimal:
    return sum((Decimal(l.amount) for l in lines if test(l)), ZERO)


def _is_earning(l: PayLine) -> bool:
    return l.kind == "wage" and l.category not in PRE_TAX | {"deduction"}


def _resolve(lines: list[PayLine]) -> list[PayLine]:
    """Work out percent lines from the fixed earnings they depend on."""
    fixed_earnings = [l for l in lines if _is_earning(l) and not l.percent]
    gross = _sum(fixed_earnings, lambda l: True)
    ote = _sum(fixed_earnings, lambda l: l.is_ote)
    out = []
    for l in lines:
        if l.percent:
            base = ote if l.kind == "super" else gross
            l = replace(l, amount=_cents(base * Decimal(l.percent) / 100))
        out.append(l)
    return out


def calculate(lines: list[PayLine], *, period: str, profile: payg.TaxProfile,
              employment_basis: str, table: TaxTable,
              ote_to_date: Decimal = ZERO, age: int | None = None) -> PayResult:
    lines = _resolve(lines)
    earnings = [l for l in lines if _is_earning(l)]
    gross = _cents(_sum(earnings, lambda l: True))
    sacrifice_super = _cents(_sum(lines, lambda l: l.category == "salary_sacrifice_super"))
    sacrifice_other = _cents(_sum(lines, lambda l: l.category == "salary_sacrifice_other"))
    sacrifice = sacrifice_super + sacrifice_other
    taxable = _cents(_sum(earnings, lambda l: l.taxable) - sacrifice)
    if taxable < 0:
        raise ValueError("salary sacrifice is larger than taxable earnings")
    tax = payg.withholding(taxable, period, profile, table)
    deductions = _cents(_sum(lines, lambda l: l.kind == "deduction" or l.category == "deduction"
                             or (l.kind == "super" and l.super_type in EMPLOYEE_SUPER_AFTER_TAX)))
    net = gross - sacrifice - tax - deductions
    if net < 0:
        raise ValueError("deductions are larger than pay after tax")

    ote = _cents(_sum(earnings, lambda l: l.is_ote))
    sg = superannuation.guarantee(ote, table, ote_to_date=ote_to_date)
    warnings = []
    worked = sum((Decimal(l.hours) for l in earnings if l.is_ote), ZERO)
    weekly_hours = worked / WEEKS_IN_PERIOD.get(period, Decimal(1))
    if age is not None and age < 18 and weekly_hours <= UNDER_18_HOURS and sg.guarantee:
        # Under 18s are owed super only for weeks they work more than 30 hours.
        sg = superannuation.SuperResult(sg.ote_counted, ZERO, sg.capped, sg.cap_known,
                                        sg.base_period)
        warnings.append("No super guarantee: the employee is under 18 and worked 30 hours "
                        "a week or less.")

    taken = {t: sum((Decimal(l.hours) for l in lines if l.leave_type == t), ZERO)
             for t in ("annual", "personal", "lwop")}
    accrual_hours = sum((Decimal(l.hours) for l in earnings
                         if l.is_ote and l.leave_type != "lwop"), ZERO)
    if not table.verified:
        warnings.append(f"Calculated with the FY{table.financial_year} table, which is "
                        f"{table.status}. This is a preview only.")
    if not sg.cap_known:
        warnings.append("No maximum contribution base is set for this year, so super is uncapped.")
    return PayResult(
        gross, taxable, tax, deductions, _cents(net), sg, sacrifice_super,
        leave.accrue(accrual_hours, employment_basis), table.financial_year, table.status,
        warnings, salary_sacrifice_other=sacrifice_other, ote=ote,
        employer_super_extra=_cents(_sum(lines, lambda l: l.kind == "super"
                                         and l.super_type in EMPLOYER_SUPER_EXTRA)),
        employer_expenses=_cents(_sum(lines, lambda l: l.kind == "expense")),
        leave_taken=taken, lines=lines)
