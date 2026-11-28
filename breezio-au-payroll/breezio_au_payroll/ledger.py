# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""The module's only door into Celerp's general ledger.

A module outside Celerp's own cannot use the internal journal service, so every
posting goes through Celerp's public accounting API with api_request, as the
signed-in user. Keeping that in one file means a later switch (for example to
first-party module journals) changes this file and nothing else.

Every journal carries an idempotency token built from what it records (a pay
run id), so a retry after a timeout cannot post the same pay run twice.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from celerp.modules.api import api_request

# The accounts payroll needs, with Celerp's default AU-agnostic chart in mind:
# 2130 Withholding Tax Payable already exists there and is reused for PAYG.
DEFAULT_ACCOUNTS = {
    "wages": ("6100", "Wages and Salaries", "expense"),
    "super_expense": ("6110", "Superannuation Expense", "expense"),
    "paygw_payable": ("2130", "Withholding Tax Payable", "liability"),
    "super_payable": ("2160", "Superannuation Payable", "liability"),
    "net_wages_payable": ("2170", "Net Wages Payable", "liability"),
    "leave_provision": ("2180", "Provision for Employee Leave", "liability"),
}


class LedgerError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"accounting API {status}: {detail}")
        self.status = status
        self.detail = detail


@dataclass
class JournalLine:
    account: str
    debit: Decimal = Decimal("0")
    credit: Decimal = Decimal("0")
    contact: str | None = None


@dataclass
class Journal:
    date: str                      # YYYY-MM-DD
    memo: str
    idempotency_token: str
    lines: list[JournalLine] = field(default_factory=list)

    def check_balanced(self) -> None:
        debits = sum((l.debit for l in self.lines), Decimal("0"))
        credits = sum((l.credit for l in self.lines), Decimal("0"))
        if debits != credits:
            raise ValueError(f"journal does not balance: debits {debits} != credits {credits}")

    def payload(self) -> dict:
        self.check_balanced()
        return {"ts": self.date, "memo": self.memo,
                "idempotency_token": self.idempotency_token,
                "entries": [{"account": l.account, "debit": float(l.debit),
                             "credit": float(l.credit),
                             **({"contact": l.contact} if l.contact else {})}
                            for l in self.lines if l.debit or l.credit]}


def _detail(r) -> str:
    try:
        body = r.json()
    except ValueError:
        return r.text[:200]
    detail = body.get("detail") if isinstance(body, dict) else None
    return detail if isinstance(detail, str) else str(body)[:200]


async def get_accounts(request) -> dict[str, dict]:
    """The company's chart, keyed by account code."""
    r = await api_request(request, "GET", "/accounting/chart")
    if r.status_code != 200:
        raise LedgerError(r.status_code, _detail(r))
    return {a["code"]: a for a in r.json().get("items", [])}


async def ensure_accounts(request, wanted: dict[str, tuple[str, str, str]] | None = None) -> dict[str, str]:
    """Create whichever payroll accounts are missing; return {purpose: code}."""
    wanted = wanted or DEFAULT_ACCOUNTS
    chart = await get_accounts(request)
    for code, name, account_type in wanted.values():
        if code in chart:
            continue
        r = await api_request(request, "POST", "/accounting/accounts",
                              json={"code": code, "name": name, "account_type": account_type})
        if r.status_code not in (200, 201):
            raise LedgerError(r.status_code, _detail(r))
    return {purpose: code for purpose, (code, _n, _t) in wanted.items()}


async def post_journal(request, journal: Journal) -> dict:
    r = await api_request(request, "POST", "/accounting/journal-entries", json=journal.payload())
    if r.status_code not in (200, 201):
        raise LedgerError(r.status_code, _detail(r))
    return r.json()
