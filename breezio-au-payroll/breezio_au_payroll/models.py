# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""The tables breezio-au-payroll owns. Every row is scoped by company_id.

Sensitive values (tax file number, bank account number) are never stored in
clear: the *_cipher column holds vault.py ciphertext and *_last3 the last three
digits for display. Nothing is hard-deleted; employees and pay items archive.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from celerp.models.base import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _id_column() -> Mapped[uuid.UUID]:
    return mapped_column(sa.Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _company_column() -> Mapped[uuid.UUID]:
    return mapped_column(sa.ForeignKey("companies.id"), nullable=False, index=True)


# STP Phase 2 employment basis codes.
EMPLOYMENT_BASIS = {"F": "Full time", "P": "Part time", "C": "Casual", "L": "Labour hire",
                    "V": "Voluntary agreement", "D": "Death beneficiary", "N": "Non-employee"}
RESIDENCY = {"resident": "Australian resident", "foreign": "Foreign resident",
             "whm": "Working holiday maker"}
MEDICARE = {"none": "No variation", "half": "Half exemption", "full": "Full exemption"}
# STP Phase 2 income types. Only SAW is calculated in 0.1.0; the others are
# recorded so the data is ready, and the calculator refuses them for now.
INCOME_TYPES = {"SAW": "Salary and wages", "CHP": "Closely held payee",
                "IAA": "Inbound assignee to Australia", "WHM": "Working holiday maker",
                "SWP": "Seasonal worker programme", "FEI": "Foreign employment income",
                "JPD": "Joint petroleum development area", "VOL": "Voluntary agreement",
                "LAB": "Labour hire", "OSP": "Other specified payments"}
# What the employee told us about their TFN. "provided" means tfn_cipher holds it;
# the other values are the ATO's substitute TFNs used in STP.
TFN_STATUS = {"provided": "Provided", "applied": "Applied for (111111111)",
              "under18": "Under 18 (333333333)", "pensioner": "Pensioner (444444444)",
              "not_provided": "Not provided (000000000)"}

# STP Phase 2 disaggregation categories a pay item reports under.
PAY_ITEM_CATEGORIES = {
    "gross": "Gross (ordinary time)", "overtime": "Overtime",
    "bonus": "Bonuses and commissions", "directors_fees": "Directors' fees",
    "allowance": "Allowance", "paid_leave": "Paid leave",
    "salary_sacrifice_super": "Salary sacrifice - super",
    "salary_sacrifice_other": "Salary sacrifice - other",
    "lump_sum": "Lump sum", "deduction": "Deduction", "resc": "Reportable employer super",
}


class PayrollSettings(Base):
    """The payer: one row per company."""

    __tablename__ = "aupay_settings"

    id: Mapped[uuid.UUID] = _id_column()
    company_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("companies.id"), nullable=False, unique=True)
    payer_name: Mapped[str] = mapped_column(sa.String(200), nullable=False, server_default="")
    abn: Mapped[str] = mapped_column(sa.String(11), nullable=False, server_default="")
    branch: Mapped[str] = mapped_column(sa.String(3), nullable=False, server_default="001")
    bms_id: Mapped[str] = mapped_column(sa.String(200), nullable=False, server_default="")
    default_pay_frequency: Mapped[str] = mapped_column(
        sa.String(12), nullable=False, server_default="fortnightly")
    # The GL accounts each payroll amount posts to, as {"wages": "6100", ...}.
    gl_accounts: Mapped[dict] = mapped_column(sa.JSON(), nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, default=_now, onupdate=_now)


class Employee(Base):
    __tablename__ = "aupay_employee"

    id: Mapped[uuid.UUID] = _id_column()
    company_id: Mapped[uuid.UUID] = _company_column()
    contact_id: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    first_name: Mapped[str] = mapped_column(sa.String(100), nullable=False, server_default="")
    last_name: Mapped[str] = mapped_column(sa.String(100), nullable=False, server_default="")
    email: Mapped[str] = mapped_column(sa.String(200), nullable=False, server_default="")
    date_of_birth: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    address: Mapped[dict] = mapped_column(sa.JSON(), nullable=False, default=dict)
    start_date: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    end_date: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)

    # ── tax ──
    employment_basis: Mapped[str] = mapped_column(sa.String(1), nullable=False, server_default="F")
    income_type: Mapped[str] = mapped_column(sa.String(3), nullable=False, server_default="SAW")
    country_code: Mapped[str] = mapped_column(sa.String(2), nullable=False, server_default="AU")
    residency: Mapped[str] = mapped_column(sa.String(10), nullable=False, server_default="resident")
    tax_free_threshold: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, server_default=sa.true())
    study_loan: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, server_default=sa.false())
    medicare_variation: Mapped[str] = mapped_column(sa.String(4), nullable=False, server_default="none")
    tfn_status: Mapped[str] = mapped_column(sa.String(14), nullable=False, server_default="not_provided")
    tfn_cipher: Mapped[str | None] = mapped_column(sa.Text(), nullable=True)
    tfn_last3: Mapped[str] = mapped_column(sa.String(3), nullable=False, server_default="")

    # ── pay ──
    pay_frequency: Mapped[str] = mapped_column(sa.String(12), nullable=False, server_default="fortnightly")
    rate_unit: Mapped[str] = mapped_column(sa.String(6), nullable=False, server_default="hour")  # hour|annual
    pay_rate: Mapped[float] = mapped_column(sa.Numeric(14, 4), nullable=False, server_default="0")
    ordinary_hours_per_week: Mapped[float] = mapped_column(
        sa.Numeric(6, 2), nullable=False, server_default="38")
    award_code: Mapped[str] = mapped_column(sa.String(20), nullable=False, server_default="")
    classification: Mapped[str] = mapped_column(sa.String(200), nullable=False, server_default="")

    # ── super and bank ──
    super_fund_usi: Mapped[str] = mapped_column(sa.String(20), nullable=False, server_default="")
    super_fund_abn: Mapped[str] = mapped_column(sa.String(11), nullable=False, server_default="")
    super_member_number: Mapped[str] = mapped_column(sa.String(50), nullable=False, server_default="")
    bank_bsb: Mapped[str] = mapped_column(sa.String(7), nullable=False, server_default="")
    bank_account_cipher: Mapped[str | None] = mapped_column(sa.Text(), nullable=True)
    bank_account_last3: Mapped[str] = mapped_column(sa.String(3), nullable=False, server_default="")
    bank_account_name: Mapped[str] = mapped_column(sa.String(32), nullable=False, server_default="")

    archived_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False, default=_now)

    __table_args__ = (sa.Index("ix_aupay_employee_name", "company_id", "last_name", "first_name"),)

    @property
    def display_name(self) -> str:
        return " ".join(p for p in (self.first_name, self.last_name) if p) or "Unnamed employee"


class PayItem(Base):
    """An earning, allowance or deduction, and how it is taxed and reported."""

    __tablename__ = "aupay_pay_item"

    id: Mapped[uuid.UUID] = _id_column()
    company_id: Mapped[uuid.UUID] = _company_column()
    code: Mapped[str] = mapped_column(sa.String(30), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    category: Mapped[str] = mapped_column(sa.String(30), nullable=False, server_default="gross")
    # The STP sub-type within the category (allowance type, leave type, lump sum letter).
    stp_subtype: Mapped[str] = mapped_column(sa.String(10), nullable=False, server_default="")
    taxable: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, server_default=sa.true())
    # Ordinary time earnings: counts toward the super guarantee.
    is_ote: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, server_default=sa.true())
    gl_account: Mapped[str] = mapped_column(sa.String(30), nullable=False, server_default="")
    archived_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)

    __table_args__ = (sa.UniqueConstraint("company_id", "code", name="uq_aupay_pay_item_code"),)


class CompanyKey(Base):
    """This company's data key, wrapped by the installation key (see vault.py)."""

    __tablename__ = "aupay_keys"

    company_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("companies.id"), primary_key=True)
    wrapped_key: Mapped[bytes] = mapped_column(sa.LargeBinary(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False, default=_now)
