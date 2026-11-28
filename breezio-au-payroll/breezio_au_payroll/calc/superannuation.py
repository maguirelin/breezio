# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""Superannuation guarantee on ordinary time earnings (OTE).

The guarantee is the table's rate times OTE, rounded to the cent, on OTE up to
the maximum contribution base for the quarter. The caller passes how much OTE
the employee has already been paid this quarter, so the cap is applied across
pay runs. Payday Super (from 1 July 2026) changes *when* super is paid; if the
FY table carries no contribution base, no cap is applied and the result says so.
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


def guarantee(ote: Decimal, table: TaxTable, *, ote_quarter_to_date: Decimal = Decimal("0")) -> SuperResult:
    if table.sg_rate is None:
        raise TableError(f"the FY{table.financial_year} table has no super guarantee rate")
    ote = max(Decimal(ote), Decimal("0"))
    base = table.max_contribution_base_quarterly
    counted, capped = ote, False
    if base is not None:
        room = max(base - Decimal(ote_quarter_to_date), Decimal("0"))
        if ote > room:
            counted, capped = room, True
    amount = (counted * table.sg_rate).quantize(CENT, rounding=ROUND_HALF_UP)
    return SuperResult(counted, amount, capped, base is not None)
