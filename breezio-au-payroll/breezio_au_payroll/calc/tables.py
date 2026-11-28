# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""Versioned tax tables: one JSON file per financial year in calc/resources/tables/.

Each file carries a `status`. Only "verified" tables may calculate a real pay
run: a table is verified once every coefficient has been checked against the
ATO's published NAT 1004 Schedule 1 (and Schedule 8 for study loans) for that
year and the golden tests against the ATO Tax Withheld Calculator pass. An
"unverified" table can be used for previews and tests, and the pay run refuses
it, so a mistyped coefficient can never reach an employee's pay.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

TABLE_FILES = ("FY2024-25.json", "FY2025-26.json", "FY2026-27.json")


class TableError(Exception):
    """No usable table: missing year, missing scale, or not verified."""


@dataclass(frozen=True)
class Band:
    """y = a * x - b for weekly earnings x below `below` (None: no upper limit)."""
    below: Decimal | None
    a: Decimal
    b: Decimal


@dataclass(frozen=True)
class TaxTable:
    financial_year: str
    effective_from: date
    effective_to: date
    status: str
    source: str
    scales: dict[str, tuple[Band, ...]]
    no_tfn_rates: dict[str, Decimal]
    stsl: dict[str, tuple[Band, ...]] | None
    sg_rate: Decimal | None
    max_contribution_base: Decimal | None
    base_period: str            # "quarter" (to 30 June 2026) or "year" (Payday Super)

    @property
    def verified(self) -> bool:
        return self.status == "verified"

    def bands(self, scale: str) -> tuple[Band, ...]:
        if scale not in self.scales:
            raise TableError(f"the FY{self.financial_year} table has no Scale {scale} coefficients yet")
        return self.scales[scale]


def _d(value) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _bands(label: str, rows) -> tuple[Band, ...]:
    bands = tuple(Band(_d(row[0]), _d(row[1]), _d(row[2])) for row in rows)
    if not bands or bands[-1].below is not None:
        raise TableError(f"{label} must end with an open band (below = null)")
    limits = [b.below for b in bands[:-1]]
    if limits != sorted(limits):
        raise TableError(f"{label} bands are not in ascending order")
    return bands


def _base_period(sup: dict) -> str:
    period = sup.get("base_period", "quarter")
    if period not in ("quarter", "year"):
        raise TableError(f"super base_period must be quarter or year, not {period!r}")
    return period


def parse_table(data: dict) -> TaxTable:
    scales = {str(scale): _bands(f"Scale {scale}", rows)
              for scale, rows in (data.get("scales") or {}).items()}
    # Schedule 8, keyed "tft_or_foreign" and "no_tft".
    stsl = {key: _bands(f"Schedule 8 {key}", rows)
            for key, rows in (data.get("stsl") or {}).items()} or None
    sup = data.get("super") or {}
    return TaxTable(
        financial_year=data["financial_year"],
        effective_from=date.fromisoformat(data["effective_from"]),
        effective_to=date.fromisoformat(data["effective_to"]),
        status=data.get("status", "unverified"),
        source=data.get("source", ""),
        scales=scales,
        no_tfn_rates={k: Decimal(str(v)) for k, v in (data.get("no_tfn_rates") or {}).items()},
        stsl=stsl,
        sg_rate=_d(sup.get("sg_rate")),
        max_contribution_base=_d(sup.get("max_contribution_base")),
        base_period=_base_period(sup),
    )


def load_tables() -> list[TaxTable]:
    """Every shipped table, read with Celerp's read_resource."""
    from celerp.modules.api import read_resource
    return [parse_table(json.loads(read_resource(__file__, f"resources/tables/{name}")))
            for name in TABLE_FILES]


def table_for(payment_date: date, tables: list[TaxTable], *, require_verified: bool) -> TaxTable:
    for table in tables:
        if table.effective_from <= payment_date <= table.effective_to:
            if require_verified and not table.verified:
                raise TableError(
                    f"the FY{table.financial_year} tax table is {table.status}: check it against "
                    f"the ATO's published schedules before paying anyone with it")
            return table
    raise TableError(f"no tax table covers a payment on {payment_date.isoformat()}")
