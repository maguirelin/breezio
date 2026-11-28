# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""Leave accrual under the National Employment Standards.

Full- and part-time employees accrue 4 weeks of annual leave and 10 days of
personal/carer's leave a year, progressively by ordinary hours worked: per
ordinary hour that is 4/52 and 2/52 of an hour. Casuals accrue neither.
Long service leave is state law and is left to a later version.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

ANNUAL_PER_HOUR = Decimal(4) / Decimal(52)
PERSONAL_PER_HOUR = Decimal(2) / Decimal(52)
PLACES = Decimal("0.0001")
ACCRUING_BASES = {"F", "P"}


@dataclass(frozen=True)
class LeaveAccrual:
    annual_hours: Decimal
    personal_hours: Decimal


def accrue(ordinary_hours: Decimal, employment_basis: str) -> LeaveAccrual:
    hours = max(Decimal(ordinary_hours), Decimal("0"))
    if employment_basis not in ACCRUING_BASES:
        return LeaveAccrual(Decimal("0"), Decimal("0"))
    return LeaveAccrual((hours * ANNUAL_PER_HOUR).quantize(PLACES, rounding=ROUND_HALF_UP),
                        (hours * PERSONAL_PER_HOUR).quantize(PLACES, rounding=ROUND_HALF_UP))
