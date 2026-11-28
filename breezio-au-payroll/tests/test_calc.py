# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""The pay calculation's mechanics: rounding, period conversion, scale choice,
super cap, leave accrual, gross to net, and table selection.

The expected amounts are worked by hand from the coefficients in the shipped
tables, so these tests prove the engine does the ATO's arithmetic. Whether the
coefficients are the ATO's is test_golden.py's job (FY2026-27 is verified
there; FY2024-25 and FY2025-26 are not).
"""
from __future__ import annotations

import json
import sys
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

MODULE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MODULE_DIR))

from breezio_au_payroll.calc import leave, pay, payg, superannuation  # noqa: E402
from breezio_au_payroll.calc.tables import TABLE_FILES, TableError, parse_table, table_for  # noqa: E402

TABLE_DIR = MODULE_DIR / "breezio_au_payroll" / "calc" / "resources" / "tables"


def _tables():
    return [parse_table(json.loads((TABLE_DIR / name).read_text())) for name in TABLE_FILES]


TABLES = _tables()
FY25 = next(t for t in TABLES if t.financial_year == "2024-25")
FY26 = next(t for t in TABLES if t.financial_year == "2025-26")
FY27 = next(t for t in TABLES if t.financial_year == "2026-27")
RESIDENT = payg.TaxProfile()


# ── period conversion and rounding ──

@pytest.mark.parametrize("earnings,period", [
    (D("1000.50"), "weekly"), (D("2001.75"), "fortnightly"),
    (D("4333.33"), "monthly"), (D("13000"), "quarterly"),
])
def test_weekly_equivalent_ignores_cents_and_adds_99(earnings, period):
    assert payg.weekly_equivalent(earnings, period) == D("1000.99")


def test_half_a_dollar_rounds_up():
    assert payg._nearest_dollar(D("142.50")) == D("143")
    assert payg._nearest_dollar(D("142.49")) == D("142")


@pytest.mark.parametrize("earnings,period,expected", [
    (D("1000"), "weekly", D("143")),        # 0.3227 x 1000.99 - 180.0385 = 142.98
    (D("2000"), "fortnightly", D("286")),   # weekly 143 x 2
    (D("4333.33"), "monthly", D("620")),    # 143 x 13 / 3 = 619.67
    (D("13000"), "quarterly", D("1859")),   # 143 x 13
])
def test_scale_2_across_periods(earnings, period, expected):
    assert payg.withholding(earnings, period, RESIDENT, FY25) == expected


def test_below_the_tax_free_threshold_withholds_nothing():
    assert payg.withholding(D("300"), "weekly", RESIDENT, FY25) == 0


def test_zero_pay_withholds_nothing():
    assert payg.withholding(D("0"), "weekly", RESIDENT, FY25) == 0


def test_scale_1_no_tax_free_threshold():
    profile = payg.TaxProfile(tax_free_threshold=False)
    assert payg.withholding(D("1000"), "weekly", profile, FY25) == D("255")   # 254.60
    assert payg.withholding(D("400"), "weekly", profile, FY25) == D("76")     # negative b band


def test_scale_3_foreign_resident():
    profile = payg.TaxProfile(residency="foreign")
    assert payg.withholding(D("1000"), "weekly", profile, FY25) == D("300")


def test_no_tfn_is_a_flat_rate_on_whole_dollars():
    no_tfn = payg.TaxProfile(tfn_status="not_provided")
    assert payg.withholding(D("1000.75"), "weekly", no_tfn, FY25) == D("470")
    foreign = payg.TaxProfile(tfn_status="not_provided", residency="foreign")
    assert payg.withholding(D("1000.75"), "weekly", foreign, FY25) == D("450")


# ── scale choice and refusals ──

@pytest.mark.parametrize("profile,scale", [
    (payg.TaxProfile(), "2"),
    (payg.TaxProfile(tax_free_threshold=False), "1"),
    (payg.TaxProfile(residency="foreign"), "3"),
    (payg.TaxProfile(tfn_status="not_provided"), "4"),
    (payg.TaxProfile(medicare_variation="full"), "5"),
    (payg.TaxProfile(medicare_variation="half"), "6"),
    (payg.TaxProfile(tfn_status="applied"), "2"),
])
def test_scale_for(profile, scale):
    assert payg.scale_for(profile) == scale


def test_a_scale_missing_from_the_table_is_refused_not_guessed():
    with pytest.raises(TableError, match="Scale 5"):
        payg.withholding(D("1000"), "weekly", payg.TaxProfile(medicare_variation="full"), FY25)


def test_study_loans_are_refused_until_schedule_8_is_entered():
    with pytest.raises(TableError, match="Schedule 8"):
        payg.withholding(D("1000"), "weekly", payg.TaxProfile(study_loan=True), FY25)


def test_working_holiday_makers_are_refused():
    with pytest.raises(TableError, match="Schedule 15"):
        payg.scale_for(payg.TaxProfile(residency="whm"))


def test_an_unknown_period_is_refused():
    with pytest.raises(ValueError):
        payg.weekly_equivalent(D("100"), "daily")


# ── tables ──

def test_tables_cover_consecutive_years():
    for earlier, later in zip(TABLES, TABLES[1:]):
        assert (later.effective_from - earlier.effective_to).days == 1


def test_table_for_picks_the_year_of_the_payment_date():
    assert table_for(date(2025, 6, 30), TABLES, require_verified=False) is FY25
    assert table_for(date(2025, 7, 1), TABLES, require_verified=False) is FY26


def test_pay_runs_refuse_an_unverified_table():
    with pytest.raises(TableError, match="unverified"):
        table_for(date(2025, 8, 1), TABLES, require_verified=True)


@pytest.mark.parametrize("earnings,period,profile,expected", [
    (D("1000"), "weekly", RESIDENT, D("138")),       # 0.3227 x 1000.99 - 185.1935 = 137.83
    (D("2000"), "fortnightly", RESIDENT, D("276")),
    (D("400"), "weekly", RESIDENT, D("6")),          # 15% band: 0.15 x 400.99 - 54.3462 = 5.80
    (D("300"), "weekly", RESIDENT, D("0")),          # below $362
    (D("1000"), "weekly", payg.TaxProfile(tax_free_threshold=False), D("249")),  # 248.67
    (D("100"), "weekly", payg.TaxProfile(tax_free_threshold=False), D("15")),    # 14.9985
])
def test_fy2026_27_scales_1_and_2(earnings, period, profile, expected):
    assert payg.withholding(earnings, period, profile, FY27) == expected


@pytest.mark.parametrize("earnings,profile,expected", [
    (D("1000"), payg.TaxProfile(residency="foreign"), D("300")),           # 299.997
    (D("1000"), payg.TaxProfile(tfn_status="not_provided"), D("470")),
    (D("1000"), payg.TaxProfile(medicare_variation="full"), D("118")),     # 0.3027 x 1000.99 - 185.1923
    (D("300"), payg.TaxProfile(medicare_variation="full"), D("0")),
    (D("900"), payg.TaxProfile(medicare_variation="half"), D("88")),       # 87.54, the <$908 band
    (D("1000"), payg.TaxProfile(medicare_variation="half"), D("122")),     # 122.44, the <$1,135 band
])
def test_fy2026_27_scales_3_to_6(earnings, profile, expected):
    assert payg.withholding(earnings, "weekly", profile, FY27) == expected


def test_fy2026_27_has_every_scale_and_is_verified():
    assert set(FY27.scales) == {"1", "2", "3", "5", "6"}
    assert set(FY27.stsl) == {"tft_or_foreign", "no_tft"}
    assert FY27.status == "verified"
    assert (FY25.status, FY26.status) == ("unverified", "unverified")


def test_fy2025_26_still_refuses_study_loans():
    with pytest.raises(TableError, match="Schedule 8"):
        payg.withholding(D("1000"), "weekly", payg.TaxProfile(study_loan=True), FY26)


LOAN = payg.TaxProfile(study_loan=True)


@pytest.mark.parametrize("earnings,period,profile,expected", [
    # Unrounded parts added, then rounded once (as the ATO calculator does):
    # Schedule 1 298.5849 + Schedule 8 (0.15 x 1500.99 - 200.5615 = 24.587) = 323.17
    (D("1500"), "weekly", LOAN, D("323")),
    (D("3000"), "fortnightly", LOAN, D("646")),
    # where rounding each part separately would differ: 247.3849 + 0.587 = 247.97
    (D("1340"), "weekly", LOAN, D("248")),
    # under $1,337 the component is nil
    (D("1000"), "weekly", LOAN, D("138")),
    # top band is 10% of all earnings: 1224.6949 + 400.099 = 1624.79
    (D("4000"), "weekly", LOAN, D("1625")),
    # no tax-free threshold: Scale 1 408.6659 + 77.087 (0.15 x 1500.99 - 148.0615)
    (D("1500"), "weekly", payg.TaxProfile(study_loan=True, tax_free_threshold=False), D("486")),
    # foreign resident uses the tax-free-threshold column: 928.6355 + 259.7156 = 1188.35
    (D("3000"), "weekly", payg.TaxProfile(study_loan=True, residency="foreign"), D("1188")),
    # no TFN: the flat rate only, no component
    (D("1000"), "weekly", payg.TaxProfile(study_loan=True, tfn_status="not_provided"), D("470")),
])
def test_fy2026_27_study_loan_component(earnings, period, profile, expected):
    assert payg.withholding(earnings, period, profile, FY27) == expected


def test_schedule_8_bands_are_checked_like_schedule_1():
    with pytest.raises(TableError, match="Schedule 8 no_tft"):
        parse_table({"financial_year": "x", "effective_from": "2024-07-01",
                     "effective_to": "2025-06-30", "stsl": {"no_tft": [[100, 0.1, 0]]}})


def test_no_table_for_a_date_outside_every_year():
    with pytest.raises(TableError, match="no tax table"):
        table_for(date(2020, 1, 1), TABLES, require_verified=False)


def test_a_table_without_an_open_last_band_is_rejected():
    with pytest.raises(TableError, match="open band"):
        parse_table({"financial_year": "x", "effective_from": "2024-07-01",
                     "effective_to": "2025-06-30", "scales": {"2": [[100, 0.1, 0]]}})


# ── super ──

def test_super_guarantee_at_12_percent():
    r = superannuation.guarantee(D("2000"), FY26)
    assert (r.guarantee, r.capped, r.cap_known) == (D("240.00"), False, True)


def test_super_to_june_2026_is_capped_at_the_quarterly_base():
    r = superannuation.guarantee(D("2000"), FY26, ote_to_date=D("61000"))
    assert (r.ote_counted, r.guarantee, r.capped, r.base_period) == (
        D("1500"), D("180.00"), True, "quarter")


def test_fy2026_27_base_is_270830_a_year():
    assert (FY27.max_contribution_base, FY27.base_period) == (D("270830"), "year")


# The ATO's worked example (Maximum contribution base, Example 1): Michael is
# paid $18,750 a month, then a $100,000 bonus on 17 May 2027.

def test_ato_example_base_pay_below_the_base():
    r = superannuation.guarantee(D("18750"), FY27, ote_to_date=D("187500"))
    assert (r.guarantee, r.capped) == (D("2250.00"), False)


def test_ato_example_bonus_crosses_the_base():
    r = superannuation.guarantee(D("100000"), FY27, ote_to_date=D("206250"))
    assert (r.ote_counted, r.guarantee, r.capped) == (D("64580"), D("7749.60"), True)


def test_ato_example_no_more_super_once_the_base_is_reached():
    r = superannuation.guarantee(D("18750"), FY27, ote_to_date=D("306250"))
    assert (r.ote_counted, r.guarantee, r.capped) == (D("0"), D("0.00"), True)


def test_a_table_without_a_base_is_uncapped_and_says_so():
    table = parse_table({"financial_year": "x", "effective_from": "2024-07-01",
                         "effective_to": "2025-06-30", "super": {"sg_rate": 0.12}})
    r = superannuation.guarantee(D("2000"), table, ote_to_date=D("999999"))
    assert (r.guarantee, r.cap_known, r.base_period) == (D("240.00"), False, None)


def test_an_unknown_base_period_is_rejected():
    with pytest.raises(TableError, match="base_period"):
        parse_table({"financial_year": "x", "effective_from": "2024-07-01",
                     "effective_to": "2025-06-30", "super": {"sg_rate": 0.12, "base_period": "month"}})


# ── leave ──

def test_full_time_leave_accrual_per_fortnight():
    a = leave.accrue(D("76"), "F")
    assert (a.annual_hours, a.personal_hours) == (D("5.8462"), D("2.9231"))


def test_casuals_accrue_no_leave():
    a = leave.accrue(D("76"), "C")
    assert (a.annual_hours, a.personal_hours) == (D("0"), D("0"))


# ── gross to net ──

def test_gross_to_net_with_salary_sacrifice_and_a_deduction():
    lines = [pay.PayLine("ORD", "gross", D("2000"), hours=D("76")),
             pay.PayLine("SS", "salary_sacrifice_super", D("100")),
             pay.PayLine("UNION", "deduction", D("50"))]
    r = pay.calculate(lines, period="fortnightly", profile=RESIDENT, employment_basis="F",
                      table=FY26)
    assert r.gross == D("2000.00")
    assert r.taxable_gross == D("1900.00")
    assert r.payg == D("254")                 # weekly 950.99 -> 126.85 -> 127, x 2
    assert r.net == D("1596.00")              # 2000 - 100 - 254 - 50
    assert r.super_guarantee.guarantee == D("240.00")
    assert r.salary_sacrifice_super == D("100.00")
    assert r.leave.annual_hours == D("5.8462")
    assert any("preview only" in w for w in r.warnings)


def test_deductions_larger_than_net_are_refused():
    lines = [pay.PayLine("ORD", "gross", D("100")), pay.PayLine("X", "deduction", D("500"))]
    with pytest.raises(ValueError, match="deductions"):
        pay.calculate(lines, period="weekly", profile=RESIDENT, employment_basis="F", table=FY26)


def test_non_ote_earnings_attract_no_super():
    lines = [pay.PayLine("OT", "overtime", D("500"), is_ote=False)]
    r = pay.calculate(lines, period="weekly", profile=RESIDENT, employment_basis="F", table=FY26)
    assert r.super_guarantee.guarantee == D("0.00")


# ── 0.3.0: tax adjustments ──

@pytest.mark.parametrize("earnings,period,offsets,expected", [
    (D("1000"), "weekly", D("2600"), D("89")),          # 138 - 1.9% x 2600 (49)
    (D("2000"), "fortnightly", D("2600"), D("177")),    # 276 - 3.8% x 2600 (98.8 -> 99)
    (D("13000"), "quarterly", D("2600"), D("1144")),    # 1794 - 25% x 2600 (650)
    (D("300"), "weekly", D("2600"), D("0")),            # never below zero
])
def test_tax_offsets_come_off_each_pay(earnings, period, offsets, expected):
    profile = payg.TaxProfile(tax_offsets_annual=offsets)
    assert payg.withholding(earnings, period, profile, FY27) == expected


def test_foreign_residents_get_no_tax_offsets():
    profile = payg.TaxProfile(residency="foreign", tax_offsets_annual=D("2600"))
    assert payg.withholding(D("1000"), "weekly", profile, FY27) == D("300")


def test_a_withholding_variation_replaces_the_scales():
    profile = payg.TaxProfile(variation_rate=D("20"))
    assert payg.withholding(D("1000.75"), "weekly", profile, FY27) == D("200")


def test_extra_tax_is_added_to_every_pay():
    profile = payg.TaxProfile(extra_tax=D("50"))
    assert payg.withholding(D("1000"), "weekly", profile, FY27) == D("188")
    assert payg.withholding(D("0"), "weekly", profile, FY27) == D("0")


# ── 0.3.0: pay item kinds ──

def test_percent_deduction_salary_sacrifice_and_employer_extras():
    lines = [pay.PayLine("BASE", "gross", D("2000"), hours=D("76")),
             pay.PayLine("UNION", "deduction", D("0"), kind="deduction", percent=D("1")),
             pay.PayLine("SS", "salary_sacrifice_super", D("0"), is_ote=False, kind="super",
                         super_type="salary_sacrifice", percent=D("5")),
             pay.PayLine("XSUPER", "employer_super", D("50"), is_ote=False, kind="super",
                         super_type="employer_additional"),
             pay.PayLine("WCOMP", "expense", D("0"), is_ote=False, kind="expense", percent=D("2"))]
    r = pay.calculate(lines, period="fortnightly", profile=RESIDENT, employment_basis="F", table=FY27)
    assert r.salary_sacrifice_super == D("100.00")      # 5% of OTE 2000
    assert r.taxable_gross == D("1900.00")
    assert r.deductions == D("20.00")                   # 1% of gross
    assert r.employer_super_extra == D("50.00")
    assert r.employer_expenses == D("40.00")            # 2% of gross, not taken from pay
    assert r.net == r.gross - r.salary_sacrifice_super - r.payg - r.deductions


def test_leave_without_pay_records_hours_and_accrues_nothing():
    lines = [pay.PayLine("BASE", "gross", D("1124.80"), hours=D("30.4")),
             pay.PayLine("LWOP", "unpaid_leave", D("0"), taxable=False, is_ote=False,
                         hours=D("7.6"), leave_type="lwop")]
    r = pay.calculate(lines, period="weekly", profile=RESIDENT, employment_basis="F", table=FY27)
    assert r.leave_taken["lwop"] == D("7.6")
    assert r.leave.annual_hours == (D("30.4") * 4 / 52).quantize(D("0.0001"))


def test_paid_leave_counts_as_taken_and_still_accrues():
    lines = [pay.PayLine("BASE", "gross", D("1124.80"), hours=D("30.4")),
             pay.PayLine("AL", "paid_leave", D("281.20"), hours=D("7.6"), leave_type="annual")]
    r = pay.calculate(lines, period="weekly", profile=RESIDENT, employment_basis="F", table=FY27)
    assert r.gross == D("1406.00") and r.leave_taken["annual"] == D("7.6")
    assert r.leave.annual_hours == (D("38") * 4 / 52).quantize(D("0.0001"))


@pytest.mark.parametrize("hours,owed", [(D("20"), False), (D("35"), True)])
def test_under_18s_get_super_only_over_30_hours_a_week(hours, owed):
    lines = [pay.PayLine("BASE", "gross", D("600"), hours=hours)]
    r = pay.calculate(lines, period="weekly", profile=RESIDENT, employment_basis="C", table=FY27, age=17)
    assert (r.super_guarantee.guarantee > 0) is owed


def test_employee_and_spouse_super_come_out_of_net_pay_and_employer_super_does_not():
    lines = [pay.PayLine("BASE", "gross", D("2000"), hours=D("76")),
             pay.PayLine("EADD", "not_reportable", D("50"), is_ote=False, kind="super",
                         super_type="employee_additional"),
             pay.PayLine("SPOUSE", "not_reportable", D("25"), is_ote=False, kind="super", super_type="spouse"),
             pay.PayLine("PROD", "unassigned", D("30"), is_ote=False, kind="super", super_type="productivity"),
             pay.PayLine("RED", "unassigned", D("20"), is_ote=False, kind="super", super_type="redundancy")]
    r = pay.calculate(lines, period="fortnightly", profile=RESIDENT, employment_basis="F", table=FY27)
    assert r.taxable_gross == D("2000.00")               # after-tax: no change to taxable pay
    assert r.deductions == D("75.00")
    assert r.net == r.gross - r.payg - D("75.00")
    assert r.employer_super_extra == D("50.00")          # productivity + redundancy
