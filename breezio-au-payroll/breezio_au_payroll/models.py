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
    "unassigned": "To be assigned", "not_reportable": "Not reportable",
    "gross": "Gross payments", "overtime": "Overtime",
    "bonus": "Bonuses and commissions", "directors_fees": "Directors' fees",
    "allowance": "Allowance", "paid_leave": "Paid leave",
    "salary_sacrifice_super": "Salary sacrifice - super",
    "salary_sacrifice_other": "Salary sacrifice - other",
    "lump_sum": "Lump sum", "deduction": "Deduction", "resc": "Reportable employer super",
    "employer_super": "Employer additional super", "expense": "Employer expense",
    "unpaid_leave": "Leave without pay",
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
    # The payer's bank account the ABA file debits (added in 0.2.0, see
    # migrations/aupay_001_settings_bank.py). The company's own account, so it is
    # stored as entered, not in the vault.
    aba_bank_code: Mapped[str] = mapped_column(sa.String(3), nullable=False, server_default="")
    aba_user_name: Mapped[str] = mapped_column(sa.String(26), nullable=False, server_default="")
    aba_user_id: Mapped[str] = mapped_column(sa.String(6), nullable=False, server_default="")
    aba_bsb: Mapped[str] = mapped_column(sa.String(7), nullable=False, server_default="")
    aba_account_number: Mapped[str] = mapped_column(sa.String(9), nullable=False, server_default="")
    aba_account_name: Mapped[str] = mapped_column(sa.String(32), nullable=False, server_default="")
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
    # 0.3.0 (migrations/aupay_002_payroll_details.py): employment and payslip details.
    gender: Mapped[str] = mapped_column(sa.String(1), nullable=False, server_default="")
    employment_category: Mapped[str] = mapped_column(sa.String(10), nullable=False, server_default="permanent")
    payslip_delivery: Mapped[str] = mapped_column(sa.String(10), nullable=False, server_default="email")
    payslip_email: Mapped[str] = mapped_column(sa.String(200), nullable=False, server_default="")
    wage_gl_account: Mapped[str] = mapped_column(sa.String(30), nullable=False, server_default="")
    # Tax adjustments from the employee's withholding declaration / ATO variation.
    withholding_variation_rate: Mapped[float | None] = mapped_column(sa.Numeric(6, 2), nullable=True)
    tax_offsets_annual: Mapped[float] = mapped_column(sa.Numeric(12, 2), nullable=False, server_default="0")
    extra_tax_per_pay: Mapped[float] = mapped_column(sa.Numeric(12, 2), nullable=False, server_default="0")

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
    # 0.3.0 (aupay_003): the name printed on payslips, when it differs from `name`.
    payslip_name: Mapped[str] = mapped_column(sa.String(200), nullable=False, server_default="")
    category: Mapped[str] = mapped_column(sa.String(30), nullable=False, server_default="gross")
    # The STP sub-type within the category (allowance type, leave type, lump sum letter).
    stp_subtype: Mapped[str] = mapped_column(sa.String(10), nullable=False, server_default="")
    taxable: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, server_default=sa.true())
    # Ordinary time earnings: counts toward the super guarantee.
    is_ote: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, server_default=sa.true())
    gl_account: Mapped[str] = mapped_column(sa.String(30), nullable=False, server_default="")
    # 0.3.0: what the item does in a pay run.
    kind: Mapped[str] = mapped_column(sa.String(12), nullable=False, server_default="wage")
    wage_basis: Mapped[str] = mapped_column(sa.String(8), nullable=False, server_default="hourly")
    rate_multiplier: Mapped[float] = mapped_column(sa.Numeric(6, 4), nullable=False, server_default="1")
    leave_type: Mapped[str] = mapped_column(sa.String(12), nullable=False, server_default="")
    super_type: Mapped[str] = mapped_column(sa.String(20), nullable=False, server_default="")
    calc_method: Mapped[str] = mapped_column(sa.String(10), nullable=False, server_default="fixed")
    default_amount: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    default_percent: Mapped[float] = mapped_column(sa.Numeric(7, 4), nullable=False, server_default="0")
    liability_account: Mapped[str] = mapped_column(sa.String(30), nullable=False, server_default="")
    archived_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)

    __table_args__ = (sa.UniqueConstraint("company_id", "code", name="uq_aupay_pay_item_code"),)


class CompanyKey(Base):
    """This company's data key, wrapped by the installation key (see vault.py)."""

    __tablename__ = "aupay_keys"

    company_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("companies.id"), primary_key=True)
    wrapped_key: Mapped[bytes] = mapped_column(sa.LargeBinary(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False, default=_now)


# ── pay runs ──────────────────────────────────────────────────────────────────

# draft: lines can change and every payslip is recalculated on each change.
# finalised: calculated with a verified tax table and locked; never edited again.
# posted: its journal is in the general ledger. paid: net pay has gone out.
# discarded: a draft that was abandoned (kept, never deleted).
PAY_RUN_STATUSES = ("draft", "finalised", "posted", "paid", "discarded")


class PayRun(Base):
    __tablename__ = "aupay_pay_run"

    id: Mapped[uuid.UUID] = _id_column()
    company_id: Mapped[uuid.UUID] = _company_column()
    period: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    period_start: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    period_end: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    payment_date: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    status: Mapped[str] = mapped_column(sa.String(10), nullable=False, server_default="draft")
    table_year: Mapped[str] = mapped_column(sa.String(10), nullable=False, server_default="")
    table_status: Mapped[str] = mapped_column(sa.String(12), nullable=False, server_default="")
    journal_id: Mapped[str] = mapped_column(sa.String(200), nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False, default=_now)
    finalised_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)

    __table_args__ = (sa.Index("ix_aupay_pay_run_date", "company_id", "payment_date"),)


class Payslip(Base):
    """One employee in one pay run. The employee's details as they were when the
    run was finalised are kept in `snapshot`, so a later edit to the employee
    never changes a finalised payslip."""

    __tablename__ = "aupay_payslip"

    id: Mapped[uuid.UUID] = _id_column()
    company_id: Mapped[uuid.UUID] = _company_column()
    pay_run_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("aupay_pay_run.id", ondelete="CASCADE"), nullable=False)
    employee_id: Mapped[uuid.UUID] = mapped_column(sa.ForeignKey("aupay_employee.id"), nullable=False)
    snapshot: Mapped[dict] = mapped_column(sa.JSON(), nullable=False, default=dict)
    gross: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    taxable_gross: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    payg: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    deductions: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    salary_sacrifice_super: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    salary_sacrifice_other: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    net: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    ote: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    super_guarantee: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    # 0.3.0: employer costs on top of pay (extra super, other expenses) and
    # the hours of leave paid out this pay.
    employer_super_extra: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    employer_expenses: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    annual_leave_taken: Mapped[float] = mapped_column(sa.Numeric(10, 4), nullable=False, server_default="0")
    personal_leave_taken: Mapped[float] = mapped_column(sa.Numeric(10, 4), nullable=False, server_default="0")
    annual_leave_hours: Mapped[float] = mapped_column(sa.Numeric(10, 4), nullable=False, server_default="0")
    personal_leave_hours: Mapped[float] = mapped_column(sa.Numeric(10, 4), nullable=False, server_default="0")
    error: Mapped[str] = mapped_column(sa.Text(), nullable=False, server_default="")
    warnings: Mapped[list] = mapped_column(sa.JSON(), nullable=False, default=list)

    __table_args__ = (
        sa.UniqueConstraint("pay_run_id", "employee_id", name="uq_aupay_payslip_employee"),
        sa.Index("ix_aupay_payslip_employee", "company_id", "employee_id"),
    )


class PayslipLine(Base):
    __tablename__ = "aupay_payslip_line"

    id: Mapped[uuid.UUID] = _id_column()
    company_id: Mapped[uuid.UUID] = _company_column()
    payslip_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("aupay_payslip.id", ondelete="CASCADE"), nullable=False, index=True)
    code: Mapped[str] = mapped_column(sa.String(30), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(200), nullable=False, server_default="")
    category: Mapped[str] = mapped_column(sa.String(30), nullable=False, server_default="gross")
    hours: Mapped[float] = mapped_column(sa.Numeric(10, 4), nullable=False, server_default="0")
    rate: Mapped[float] = mapped_column(sa.Numeric(14, 4), nullable=False, server_default="0")
    amount: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    taxable: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, server_default=sa.true())
    is_ote: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, server_default=sa.true())
    gl_account: Mapped[str] = mapped_column(sa.String(30), nullable=False, server_default="")
    position: Mapped[int] = mapped_column(sa.Integer(), nullable=False, server_default="0")
    # 0.3.0: the pay item a line came from and how the engine treats it.
    pay_item_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(as_uuid=True), nullable=True)
    kind: Mapped[str] = mapped_column(sa.String(12), nullable=False, server_default="wage")
    leave_type: Mapped[str] = mapped_column(sa.String(12), nullable=False, server_default="")
    super_type: Mapped[str] = mapped_column(sa.String(20), nullable=False, server_default="")
    percent: Mapped[float] = mapped_column(sa.Numeric(7, 4), nullable=False, server_default="0")
    liability_account: Mapped[str] = mapped_column(sa.String(30), nullable=False, server_default="")
    # The automatic base salary line, which shrinks by the leave and unpaid hours taken.
    auto: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, server_default=sa.false())


# ── 0.3.0: per-employee pay items, leave and opening balances ────────────────

PAY_ITEM_KINDS = {"wage": "Salary and wages", "deduction": "Deduction",
                  "super": "Superannuation", "expense": "Employer expense", "tax": "Tax"}
LEAVE_TYPES = {"annual": "Annual leave", "personal": "Personal/carer's leave",
               "lwop": "Leave without pay"}
SUPER_TYPES = {"sg": "Superannuation guarantee (expense)",
               "salary_sacrifice": "Salary sacrifice (deduction)",
               "employee_additional": "Employee additional (deduction)",
               "spouse": "Spouse (deduction)",
               "employer_additional": "Employer additional (expense)",
               "productivity": "Productivity (expense)",
               "redundancy": "Redundancy (expense)"}
# Super the employee pays from net pay after tax, and super the employer pays on top.
EMPLOYEE_SUPER_AFTER_TAX = frozenset({"employee_additional", "spouse"})
EMPLOYER_SUPER_EXTRA = frozenset({"employer_additional", "productivity", "redundancy"})


class EmployeePayItem(Base):
    """A pay item allocated to one employee, with its standard amount.

    Allocated items are the ones a pay run offers for this employee. A standard
    amount, hours or percentage puts the item on every new pay run (the
    employee's "standard pay"); leave them at zero to allocate without paying.
    """

    __tablename__ = "aupay_employee_pay_item"

    id: Mapped[uuid.UUID] = _id_column()
    company_id: Mapped[uuid.UUID] = _company_column()
    employee_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("aupay_employee.id", ondelete="CASCADE"), nullable=False, index=True)
    pay_item_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("aupay_pay_item.id", ondelete="CASCADE"), nullable=False)
    standard_hours: Mapped[float] = mapped_column(sa.Numeric(10, 4), nullable=False, server_default="0")
    standard_amount: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")
    standard_percent: Mapped[float] = mapped_column(sa.Numeric(7, 4), nullable=False, server_default="0")
    position: Mapped[int] = mapped_column(sa.Integer(), nullable=False, server_default="0")

    __table_args__ = (sa.UniqueConstraint("employee_id", "pay_item_id", name="uq_aupay_employee_pay_item"),)


class LeaveAdjustment(Base):
    """Hours added to (or taken from) a leave balance outside pay runs: the
    balance carried over from a previous system, or a correction."""

    __tablename__ = "aupay_leave_adjustment"

    id: Mapped[uuid.UUID] = _id_column()
    company_id: Mapped[uuid.UUID] = _company_column()
    employee_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("aupay_employee.id", ondelete="CASCADE"), nullable=False, index=True)
    leave_type: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    kind: Mapped[str] = mapped_column(sa.String(12), nullable=False, server_default="adjustment")
    hours: Mapped[float] = mapped_column(sa.Numeric(10, 4), nullable=False)
    effective_date: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    note: Mapped[str] = mapped_column(sa.String(200), nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False, default=_now)


class PayHistory(Base):
    """Opening year-to-date pay for one employee, one pay item, one month:
    what was paid before this module (or before the employee joined it) in the
    current financial year. It counts toward year-to-date totals and the super
    maximum contribution base."""

    __tablename__ = "aupay_pay_history"

    id: Mapped[uuid.UUID] = _id_column()
    company_id: Mapped[uuid.UUID] = _company_column()
    employee_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("aupay_employee.id", ondelete="CASCADE"), nullable=False, index=True)
    pay_item_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("aupay_pay_item.id", ondelete="CASCADE"), nullable=False)
    month: Mapped[date] = mapped_column(sa.Date(), nullable=False)   # first day of the month
    hours: Mapped[float] = mapped_column(sa.Numeric(10, 4), nullable=False, server_default="0")
    amount: Mapped[float] = mapped_column(sa.Numeric(14, 2), nullable=False, server_default="0")

    __table_args__ = (sa.UniqueConstraint("employee_id", "pay_item_id", "month",
                                          name="uq_aupay_pay_history"),)
