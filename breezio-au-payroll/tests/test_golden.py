# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""Golden cases: amounts the ATO's own Tax Withheld Calculator gives.

Fill GOLDEN for a year by running the ATO calculator at
https://www.ato.gov.au/calculators-and-tools/tax-withheld-calculator for a
grid of earnings, periods and declarations, and copying its answers here. A
table may be marked "verified" only once its cases are entered and pass; the
check below fails any verified table with no golden cases behind it.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from breezio_au_payroll.calc import payg
from breezio_au_payroll.calc.tables import TABLE_FILES, parse_table, table_for

TABLE_DIR = Path(__file__).resolve().parents[1] / "breezio_au_payroll" / "calc" / "resources" / "tables"
TABLES = [parse_table(json.loads((TABLE_DIR / n).read_text())) for n in TABLE_FILES]

# (payment date, period, earnings, TaxProfile kwargs, ATO calculator amount)
GOLDEN: list[tuple[date, str, str, dict, str]] = []


def test_every_verified_table_has_golden_cases():
    for table in TABLES:
        if table.verified:
            covered = [g for g in GOLDEN if table.effective_from <= g[0] <= table.effective_to]
            assert len(covered) >= 20, f"FY{table.financial_year} is verified with too few golden cases"


@pytest.mark.parametrize("paid,period,earnings,profile,expected", GOLDEN)
def test_matches_the_ato_calculator(paid, period, earnings, profile, expected):
    table = table_for(paid, TABLES, require_verified=False)
    assert payg.withholding(D(earnings), period, payg.TaxProfile(**profile), table) == D(expected)
