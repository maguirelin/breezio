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
#
# FY2026-27: read from the ATO "Tax withheld for individuals calculator"
# (https://www.ato.gov.au/single-page-applications/tax-withheld-calculator,
# "applies to payments made in the 2026-27 income year") on 29 November 2026.
# Every case: no tax offsets, no Medicare levy reduction, no spouse, no
# dependants. The calculator takes whole dollars only.
FY27 = date(2026, 7, 9)
NO_TFT = {"tax_free_threshold": False}
LOAN = {"study_loan": True}
FOREIGN = {"residency": "foreign"}
GOLDEN: list[tuple[date, str, str, dict, str]] = [
    # Scale 2, weekly, one amount in every band
    (FY27, "weekly", "300", {}, "0"),
    (FY27, "weekly", "450", {}, "13"),
    (FY27, "weekly", "600", {}, "42"),
    (FY27, "weekly", "700", {}, "65"),
    (FY27, "weekly", "800", {}, "83"),
    (FY27, "weekly", "1000", {}, "138"),
    (FY27, "weekly", "2000", {}, "459"),
    (FY27, "weekly", "3000", {}, "807"),
    (FY27, "weekly", "5000", {}, "1695"),
    # other pay periods
    (FY27, "fortnightly", "2000", {}, "276"),
    (FY27, "monthly", "5000", {}, "810"),
    (FY27, "quarterly", "5000", {}, "39"),
    (FY27, "quarterly", "13000", {}, "1794"),
    # Scale 1: tax-free threshold not claimed
    (FY27, "weekly", "150", NO_TFT, "22"),
    (FY27, "weekly", "1000", NO_TFT, "249"),
    # Scale 3: foreign resident
    (FY27, "weekly", "1000", FOREIGN, "300"),
    (FY27, "weekly", "3000", FOREIGN, "929"),
    # Scale 4: no TFN
    (FY27, "weekly", "1000", {"tfn_status": "not_provided"}, "470"),
    (FY27, "weekly", "1000", {"tfn_status": "not_provided", **FOREIGN}, "450"),
    # Scales 5 and 6: Medicare levy exemption
    (FY27, "weekly", "1000", {"medicare_variation": "full"}, "118"),
    (FY27, "weekly", "1000", {"medicare_variation": "half"}, "122"),
    (FY27, "weekly", "900", {"medicare_variation": "half"}, "88"),
    # Schedule 8: study and training support loans
    (FY27, "weekly", "1340", LOAN, "248"),
    (FY27, "weekly", "1346", LOAN, "251"),
    (FY27, "weekly", "1500", LOAN, "323"),
    (FY27, "weekly", "4000", LOAN, "1625"),
    (FY27, "weekly", "1500", {**LOAN, **NO_TFT}, "486"),
    (FY27, "weekly", "3000", {**LOAN, **FOREIGN}, "1188"),
    (FY27, "fortnightly", "3000", LOAN, "646"),
    (FY27, "monthly", "6500", LOAN, "1400"),
    # Tax offsets (checked the same day): 1.9% weekly, 8.3% monthly, never below zero
    (FY27, "weekly", "1000", {"tax_offsets_annual": D("2600")}, "89"),
    (FY27, "monthly", "1000", {"tax_offsets_annual": D("2600")}, "0"),
]


def test_every_verified_table_has_golden_cases():
    for table in TABLES:
        if table.verified:
            covered = [g for g in GOLDEN if table.effective_from <= g[0] <= table.effective_to]
            assert len(covered) >= 20, f"FY{table.financial_year} is verified with too few golden cases"


@pytest.mark.parametrize("paid,period,earnings,profile,expected", GOLDEN)
def test_matches_the_ato_calculator(paid, period, earnings, profile, expected):
    table = table_for(paid, TABLES, require_verified=False)
    assert payg.withholding(D(earnings), period, payg.TaxProfile(**profile), table) == D(expected)
