# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""The general ledger journal for one finalised pay run. Pure: no I/O.

    Dr  Wages (each earning line's own account, else
        the employee's wage account, else 6100)        gross earnings
    Dr  Superannuation expense                         super guarantee + employer additional super
    Dr  Each employer expense line's account           employer expenses
        Cr  PAYG withholding payable                   tax withheld
        Cr  Superannuation payable                     SG + salary sacrifice + employer additional
        Cr  Each deduction's account, else
            Payroll deductions payable                 deductions + other salary sacrifice
        Cr  Each expense's account, else
            Employer payroll expenses payable          employer expenses
        Cr  Net wages payable                          net pay

It balances because net = gross - salary sacrifice - PAYG - deductions, and the
employer's own costs are debited and credited in equal amounts. Paying the net
wages, the ATO and the super funds later clears the payable accounts through
the bank in Celerp. Leave provisions are not journalled yet.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

PRE_TAX = {"salary_sacrifice_super", "salary_sacrifice_other"}

# purpose: (default code, account name, account type)
DEFAULT_ACCOUNTS = {
    "wages": ("6100", "Wages and Salaries", "expense"),
    "super_expense": ("6110", "Superannuation Expense", "expense"),
    "payroll_expenses": ("6120", "Payroll Expenses", "expense"),
    "paygw_payable": ("2130", "Withholding Tax Payable", "liability"),
    "super_payable": ("2160", "Superannuation Payable", "liability"),
    "net_wages_payable": ("2170", "Net Wages Payable", "liability"),
    "deductions_payable": ("2190", "Payroll Deductions Payable", "liability"),
    "expenses_payable": ("2195", "Employer Payroll Expenses Payable", "liability"),
}


@dataclass(frozen=True)
class Posting:
    account: str
    debit: Decimal = Decimal("0")
    credit: Decimal = Decimal("0")


def account_codes(overrides: dict[str, str] | None) -> dict[str, str]:
    """{purpose: code}, the company's own choices over the defaults."""
    overrides = overrides or {}
    return {purpose: (overrides.get(purpose) or default[0])
            for purpose, default in DEFAULT_ACCOUNTS.items()}


def _is_earning(line: dict) -> bool:
    return line.get("kind", "wage") == "wage" and line["category"] not in PRE_TAX | {"deduction"}


def pay_run_postings(payslips: list[dict], codes: dict[str, str]) -> list[Posting]:
    """`payslips`: each {"lines": [{"category", "amount", "gl_account", "kind",
    "liability_account"}...], "wage_account", "payg", "super_guarantee",
    "employer_super_extra", "salary_sacrifice_super", "salary_sacrifice_other",
    "net"} with Decimal amounts."""
    debits: dict[str, Decimal] = defaultdict(Decimal)
    credits: dict[str, Decimal] = defaultdict(Decimal)
    for slip in payslips:
        wage_account = slip.get("wage_account") or codes["wages"]
        for line in slip["lines"]:
            amount = Decimal(line["amount"])
            kind = line.get("kind", "wage")
            if _is_earning(line):
                debits[line.get("gl_account") or wage_account] += amount
            elif kind == "deduction" or line["category"] == "deduction":
                credits[line.get("liability_account") or codes["deductions_payable"]] += amount
            elif line["category"] == "salary_sacrifice_other":
                credits[line.get("liability_account") or codes["deductions_payable"]] += amount
            elif kind == "super" and line.get("super_type") in ("employee_additional", "spouse"):
                credits[codes["super_payable"]] += amount   # taken from net pay, owed to the fund
            elif kind == "expense":
                debits[line.get("gl_account") or codes["payroll_expenses"]] += amount
                credits[line.get("liability_account") or codes["expenses_payable"]] += amount
        extra_super = Decimal(slip.get("employer_super_extra", 0))
        debits[codes["super_expense"]] += Decimal(slip["super_guarantee"]) + extra_super
        credits[codes["paygw_payable"]] += Decimal(slip["payg"])
        credits[codes["super_payable"]] += (Decimal(slip["super_guarantee"]) + extra_super
                                            + Decimal(slip["salary_sacrifice_super"]))
        credits[codes["net_wages_payable"]] += Decimal(slip["net"])
    postings = [Posting(code, debit=amount) for code, amount in sorted(debits.items()) if amount]
    postings += [Posting(code, credit=amount) for code, amount in sorted(credits.items()) if amount]
    total_dr = sum((p.debit for p in postings), Decimal("0"))
    total_cr = sum((p.credit for p in postings), Decimal("0"))
    if total_dr != total_cr:
        raise ValueError(f"pay run journal does not balance: Dr {total_dr} != Cr {total_cr}")
    return postings
