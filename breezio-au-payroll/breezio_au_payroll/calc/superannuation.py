# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""Superannuation guarantee on ordinary time earnings / qualifying earnings.

The guarantee is the table's rate times the earnings, rounded to the cent, on
earnings up to the maximum contribution base. How the base applies depends on
the year:

- up to 30 June 2026, it is a limit per quarter (the quarterly SG rules);
- from 1 July 2026 (Payday Super), it is a limit per financial year: once an
  employee's qualifying earnings for the year reach it, no more SG is due on
  further qualifying earnings that year. (ATO, "Maximum contribution base".)

The caller passes the earnings already paid in the table's base period (this
quarter, or this financial year), so the cap carries across pay runs and the
payday that crosses it gets SG on only the part below the base.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from breezio_au_payroll.calc.tables import TableError, TaxTable

CENT = Decimal("0.01")


@dataclass(frozen=True)
class SuperResult:
    ote_counted: Decimal
    guarantee: Decimal
    capped: bool
    cap_known: bool
    base_period: str | None       # "quarter" | "year" | None when unknown


def guarantee(ote: Decimal, table: TaxTable, *, ote_to_date: Decimal = Decimal("0")) -> SuperResult:
    """SG on `ote` paid now, given `ote_to_date` already paid in the base period."""
    if table.sg_rate is None:
        raise TableError(f"the FY{table.financial_year} table has no super guarantee rate")
    ote = max(Decimal(ote), Decimal("0"))
    base = table.max_contribution_base
    counted, capped = ote, False
    if base is not None:
        room = max(base - Decimal(ote_to_date), Decimal("0"))
        if ote > room:
            counted, capped = room, True
    amount = (counted * table.sg_rate).quantize(CENT, rounding=ROUND_HALF_UP)
    return SuperResult(counted, amount, capped, base is not None,
                       table.base_period if base is not None else None)
