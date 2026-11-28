# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""PAYG withholding by the NAT 1004 Schedule 1 formula.

The ATO's method, step by step:

1. Turn the period's earnings into weekly earnings x:
   weekly: ignore cents; fortnightly: halve, ignore cents;
   monthly: add a cent if the cents are 33, multiply by 3/13, ignore cents;
   quarterly: divide by 13, ignore cents. Then add 99 cents.
2. Withholding y = a*x - b, with a and b from the band x falls below. With a
   study loan, add the unrounded Schedule 8 component. Round the total to the
   nearest dollar (50 cents rounds up). Never below zero.
3. Back to the period: fortnightly y*2; monthly y*13/3, rounded to the nearest
   dollar; quarterly y*13.

Scale 4 (no TFN given) is a flat rate on earnings with cents ignored, and the
result's cents ignored.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal

from breezio_au_payroll.calc.tables import TableError, TaxTable

PERIODS = ("weekly", "fortnightly", "monthly", "quarterly")
CENT = Decimal("0.01")
DOLLAR = Decimal("1")
NINETY_NINE = Decimal("0.99")


@dataclass(frozen=True)
class TaxProfile:
    """What decides the scale. Mirrors the employee's TFN declaration."""
    residency: str = "resident"          # resident | foreign | whm
    tax_free_threshold: bool = True
    medicare_variation: str = "none"     # none | half | full
    tfn_status: str = "provided"         # provided | applied | under18 | pensioner | not_provided
    study_loan: bool = False
    # An ATO-approved withholding variation: this percentage of earnings replaces
    # the schedules entirely. None when there is no variation.
    variation_rate: Decimal | None = None
    # Tax offsets the employee claims in their withholding declaration, per year.
    tax_offsets_annual: Decimal = Decimal("0")
    # Extra withholding the employee asked for, added to every pay.
    extra_tax: Decimal = Decimal("0")


# The share of a yearly tax offset taken off each pay (NAT 1004 Schedule 1;
# confirmed with the ATO Tax Withheld Calculator on 29 Nov 2026: a $2,600
# offset takes $49 off a weekly pay and $216 off a monthly one).
OFFSET_SHARE = {"weekly": Decimal("0.019"), "fortnightly": Decimal("0.038"),
                "monthly": Decimal("0.083"), "quarterly": Decimal("0.25")}
# Offsets are claimed by Australian residents with a TFN (Scales 1, 2, 5, 6).
OFFSET_SCALES = {"1", "2", "5", "6"}


def _floor(value: Decimal) -> Decimal:
    return value.quantize(DOLLAR, rounding=ROUND_FLOOR)


def _nearest_dollar(value: Decimal) -> Decimal:
    return value.quantize(DOLLAR, rounding=ROUND_HALF_UP)


def scale_for(profile: TaxProfile) -> str:
    """The Schedule 1 scale number, or "4" for no TFN."""
    if profile.tfn_status == "not_provided":
        return "4"
    if profile.residency == "whm":
        raise TableError("working holiday makers are taxed under Schedule 15, which 0.1.0 does not calculate")
    if profile.residency == "foreign":
        return "3"
    if not profile.tax_free_threshold:
        return "1"
    return {"none": "2", "half": "6", "full": "5"}[profile.medicare_variation]


def weekly_equivalent(earnings: Decimal, period: str) -> Decimal:
    if period == "weekly":
        base = _floor(earnings)
    elif period == "fortnightly":
        base = _floor(earnings / 2)
    elif period == "monthly":
        if earnings.quantize(CENT) % DOLLAR == Decimal("0.33"):
            earnings = earnings + CENT
        base = _floor(earnings * 3 / 13)
    elif period == "quarterly":
        base = _floor(earnings / 13)
    else:
        raise ValueError(f"unknown pay period {period!r}")
    return base + NINETY_NINE


def weekly_amount(x: Decimal, bands) -> Decimal:
    """y = a*x - b for the band x falls in, unrounded and never below zero."""
    for band in bands:
        if band.below is None or x < band.below:
            return max(band.a * x - band.b, Decimal("0"))
    raise TableError("no band matched")  # unreachable: parse_table requires an open last band


def weekly_withholding(x: Decimal, bands) -> Decimal:
    return _nearest_dollar(weekly_amount(x, bands))


def withholding(earnings: Decimal, period: str, profile: TaxProfile, table: TaxTable) -> Decimal:
    """Whole dollars of PAYG to withhold from `earnings` taxable gross for one period."""
    earnings = Decimal(earnings)
    if earnings <= 0:
        return Decimal("0")
    return scheduled_withholding(earnings, period, profile, table) + Decimal(profile.extra_tax or 0)


def scheduled_withholding(earnings: Decimal, period: str, profile: TaxProfile,
                          table: TaxTable) -> Decimal:
    """The schedule amount, before any extra tax the employee asked for."""
    if profile.variation_rate is not None:
        return _floor(_floor(earnings) * Decimal(profile.variation_rate) / 100)
    scale = scale_for(profile)
    if scale == "4":
        key = "foreign" if profile.residency == "foreign" else "resident"
        return _floor(_floor(earnings) * table.no_tfn_rates[key])
    x = weekly_equivalent(earnings, period)
    weekly = weekly_amount(x, table.bands(scale))
    if profile.study_loan:
        weekly += weekly_amount(x, study_loan_bands(profile, table))
    tax = _to_period(_nearest_dollar(weekly), period)
    offsets = Decimal(profile.tax_offsets_annual or 0)
    if offsets > 0 and scale in OFFSET_SCALES:
        tax = max(tax - _nearest_dollar(offsets * OFFSET_SHARE[period]), Decimal("0"))
    return tax


def study_loan_bands(profile: TaxProfile, table: TaxTable):
    """Schedule 8: the study and training support loan component.

    Its own coefficients on the same weekly earnings x. The unrounded component
    is added to the unrounded Schedule 1 amount and the sum is rounded once, then
    converted to the period. That is how the ATO's Tax Withheld Calculator does
    it (checked 29 Nov 2026: $1,340, $1,346 and $1,500 a week with a loan give
    $248, $251 and $323; rounding the two parts separately gives $248, $250 and
    $324). Foreign residents and anyone claiming the tax-free threshold use one
    table; residents not claiming it use the other.
    """
    key = ("tft_or_foreign" if profile.residency == "foreign" or profile.tax_free_threshold
           else "no_tft")
    bands = (table.stsl or {}).get(key)
    if not bands:
        raise TableError("study and training support loan withholding (Schedule 8) is not entered "
                         f"in the FY{table.financial_year} table yet")
    return bands


def _to_period(weekly: Decimal, period: str) -> Decimal:
    if period == "weekly":
        return weekly
    if period == "fortnightly":
        return weekly * 2
    if period == "monthly":
        return _nearest_dollar(weekly * 13 / 3)
    return weekly * 13
