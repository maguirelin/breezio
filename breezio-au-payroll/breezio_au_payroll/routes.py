# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""API routes for breezio-au-payroll, mounted under /api/payroll.

Every route requires manage_accounting: payroll holds tax file numbers, bank
accounts and pay rates. Every query is scoped to the caller's company, and a row
from another company is a 404. Tax file numbers and bank account numbers are
accepted in clear, encrypted before they are stored, and never returned: the
API only ever sends the last three digits.
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from celerp.db import get_session
from celerp.services.auth import get_current_company_id, get_current_user
from celerp.services.permissions import require_permission

from breezio_au_payroll import aba, balances, defaults, journal, payrun, payslip_pdf, vault
from breezio_au_payroll.calc import pay as pay_calc
from breezio_au_payroll.calc.payg import PERIODS
from breezio_au_payroll.calc.tables import TableError, load_tables, table_for
from breezio_au_payroll.models import (
    EMPLOYMENT_BASIS, INCOME_TYPES, MEDICARE, PAY_ITEM_CATEGORIES, RESIDENCY, TFN_STATUS,
    LEAVE_TYPES, PAY_ITEM_KINDS, SUPER_TYPES, Employee, EmployeePayItem, LeaveAdjustment,
    PayHistory, PayItem, PayrollSettings, PayRun, Payslip, PayslipLine,
)
from breezio_au_payroll.payrun import PayRunError, age_on, hourly_rate, hours_per_pay, profile_of

router = APIRouter(prefix="/api/payroll", tags=["payroll"],
                   dependencies=[Depends(get_current_user),
                                 require_permission("manage_accounting")])

TABLES = load_tables()
LOCKED_STATUSES = payrun.LOCKED


# ── validation helpers ────────────────────────────────────────────────────────

def _digits(value: str) -> str:
    return re.sub(r"[\s-]", "", value or "")


def valid_tfn(tfn: str) -> bool:
    """The ATO's TFN check: weights 1,4,3,7,5,8,6,9,10, sum divisible by 11."""
    tfn = _digits(tfn)
    if not re.fullmatch(r"\d{8,9}", tfn):
        return False
    weights = (1, 4, 3, 7, 5, 8, 6, 9, 10) if len(tfn) == 9 else (10, 7, 8, 4, 6, 3, 5, 1)
    return sum(int(d) * w for d, w in zip(tfn, weights)) % 11 == 0


def valid_abn(abn: str) -> bool:
    """The ABR's ABN check: subtract 1 from the first digit, weighted sum divisible by 89."""
    abn = _digits(abn)
    if not re.fullmatch(r"\d{11}", abn):
        return False
    digits = [int(d) for d in abn]
    digits[0] -= 1
    weights = (10, 1, 3, 5, 7, 9, 11, 13, 15, 17, 19)
    return sum(d * w for d, w in zip(digits, weights)) % 89 == 0


def _choice(value: str | None, allowed: dict, field: str) -> None:
    if value is not None and value not in allowed:
        raise HTTPException(422, f"{field} must be one of: {', '.join(allowed)}")


def _as_uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        raise HTTPException(404, "Employee not found") from None


# ── serialization ─────────────────────────────────────────────────────────────

def serialize_employee(e: Employee) -> dict:
    return {
        "id": str(e.id), "name": e.display_name, "first_name": e.first_name,
        "last_name": e.last_name, "email": e.email, "contact_id": e.contact_id,
        "date_of_birth": e.date_of_birth.isoformat() if e.date_of_birth else None,
        "start_date": e.start_date.isoformat() if e.start_date else None,
        "end_date": e.end_date.isoformat() if e.end_date else None,
        "employment_basis": e.employment_basis, "income_type": e.income_type,
        "country_code": e.country_code, "residency": e.residency,
        "tax_free_threshold": e.tax_free_threshold, "study_loan": e.study_loan,
        "medicare_variation": e.medicare_variation, "tfn_status": e.tfn_status,
        "tfn_masked": f"*** *** {e.tfn_last3}" if e.tfn_last3 else "",
        "pay_frequency": e.pay_frequency, "rate_unit": e.rate_unit,
        "pay_rate": float(e.pay_rate or 0),
        "ordinary_hours_per_week": float(e.ordinary_hours_per_week or 0),
        "award_code": e.award_code, "classification": e.classification,
        "super_fund_usi": e.super_fund_usi, "super_fund_abn": e.super_fund_abn,
        "super_member_number": e.super_member_number, "bank_bsb": e.bank_bsb,
        "bank_account_masked": f"***{e.bank_account_last3}" if e.bank_account_last3 else "",
        "bank_account_name": e.bank_account_name,
        "gender": e.gender, "employment_category": e.employment_category,
        "payslip_delivery": e.payslip_delivery, "payslip_email": e.payslip_email,
        "wage_gl_account": e.wage_gl_account,
        "withholding_variation_rate": (float(e.withholding_variation_rate)
                                       if e.withholding_variation_rate is not None else None),
        "tax_offsets_annual": float(e.tax_offsets_annual or 0),
        "extra_tax_per_pay": float(e.extra_tax_per_pay or 0),
        "hourly_rate": float(hourly_rate(e)),
        "hours_per_pay": float(hours_per_pay(e, e.pay_frequency)) if e.pay_frequency in PERIODS else 0.0,
        "age": age_on(e.date_of_birth, date.today()),
        "archived": e.archived_at is not None,
    }


ABA_FIELDS = ("aba_bank_code", "aba_user_name", "aba_user_id", "aba_bsb",
              "aba_account_number", "aba_account_name")


def serialize_settings(s: PayrollSettings | None) -> dict:
    if s is None:
        return {"configured": False, "payer_name": "", "abn": "", "branch": "001", "bms_id": "",
                "default_pay_frequency": "fortnightly", "gl_accounts": {},
                **{f: "" for f in ABA_FIELDS}}
    return {"configured": True, "payer_name": s.payer_name, "abn": s.abn, "branch": s.branch,
            "bms_id": s.bms_id, "default_pay_frequency": s.default_pay_frequency,
            "gl_accounts": s.gl_accounts or {},
            "aba_bank_code": s.aba_bank_code, "aba_user_name": s.aba_user_name,
            "aba_user_id": s.aba_user_id, "aba_bsb": s.aba_bsb,
            "aba_account_number": s.aba_account_number, "aba_account_name": s.aba_account_name}


def serialize_pay_item(p: PayItem) -> dict:
    return {"id": str(p.id), "code": p.code, "name": p.name, "payslip_name": p.payslip_name,
            "category": p.category,
            "stp_subtype": p.stp_subtype, "taxable": p.taxable, "is_ote": p.is_ote,
            "gl_account": p.gl_account, "kind": p.kind, "wage_basis": p.wage_basis,
            "rate_multiplier": float(p.rate_multiplier or 1), "leave_type": p.leave_type,
            "super_type": p.super_type, "calc_method": p.calc_method,
            "default_amount": float(p.default_amount or 0),
            "default_percent": float(p.default_percent or 0),
            "liability_account": p.liability_account, "archived": p.archived_at is not None,
            "system": p.code in defaults.SYSTEM_CODES}


# ── payloads ──────────────────────────────────────────────────────────────────

class SettingsIn(BaseModel):
    payer_name: str | None = Field(default=None, max_length=200)
    abn: str | None = None
    branch: str | None = Field(default=None, pattern=r"^\d{3}$")
    bms_id: str | None = Field(default=None, max_length=200)
    default_pay_frequency: str | None = None
    gl_accounts: dict[str, str] | None = None
    aba_bank_code: str | None = Field(default=None, pattern=r"^[A-Za-z]{3}$")
    aba_user_name: str | None = Field(default=None, max_length=26)
    aba_user_id: str | None = Field(default=None, pattern=r"^\d{6}$")
    aba_bsb: str | None = Field(default=None, pattern=r"^\d{3}-?\d{3}$")
    aba_account_number: str | None = Field(default=None, pattern=r"^\d{1,9}$")
    aba_account_name: str | None = Field(default=None, max_length=32)


class EmployeeIn(BaseModel):
    first_name: str | None = Field(default=None, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)
    email: str | None = Field(default=None, max_length=200)
    contact_id: str | None = None
    date_of_birth: date | None = None
    start_date: date | None = None
    end_date: date | None = None
    employment_basis: str | None = None
    income_type: str | None = None
    country_code: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    residency: str | None = None
    tax_free_threshold: bool | None = None
    study_loan: bool | None = None
    medicare_variation: str | None = None
    tfn_status: str | None = None
    tfn: str | None = None                       # write-only
    pay_frequency: str | None = None
    rate_unit: str | None = None
    pay_rate: Decimal | None = Field(default=None, ge=0)
    ordinary_hours_per_week: Decimal | None = Field(default=None, ge=0, le=168)
    award_code: str | None = Field(default=None, max_length=20)
    classification: str | None = Field(default=None, max_length=200)
    super_fund_usi: str | None = Field(default=None, max_length=20)
    super_fund_abn: str | None = None
    super_member_number: str | None = Field(default=None, max_length=50)
    bank_bsb: str | None = Field(default=None, pattern=r"^(\d{3}-?\d{3})?$")
    bank_account: str | None = None              # write-only
    bank_account_name: str | None = Field(default=None, max_length=32)
    gender: str | None = Field(default=None, pattern=r"^[MFX]?$")
    employment_category: str | None = None
    payslip_delivery: str | None = None
    payslip_email: str | None = Field(default=None, max_length=200)
    wage_gl_account: str | None = Field(default=None, max_length=30)
    withholding_variation_rate: Decimal | None = Field(default=None, ge=0, le=100)
    tax_offsets_annual: Decimal | None = Field(default=None, ge=0)
    extra_tax_per_pay: Decimal | None = Field(default=None, ge=0)


class PayItemIn(BaseModel):
    code: str = Field(min_length=1, max_length=30)
    name: str = Field(min_length=1, max_length=200)
    payslip_name: str = Field(default="", max_length=200)
    category: str = "gross"
    stp_subtype: str = Field(default="", max_length=10)
    taxable: bool = True
    is_ote: bool = True
    gl_account: str = Field(default="", max_length=30)
    kind: str = "wage"
    wage_basis: str = "hourly"
    rate_multiplier: Decimal = Field(default=Decimal("1"), gt=0, le=10)
    leave_type: str = ""
    super_type: str = ""
    calc_method: str = "fixed"
    default_amount: Decimal = Field(default=Decimal("0"), ge=0)
    default_percent: Decimal = Field(default=Decimal("0"), ge=0, le=100)
    liability_account: str = Field(default="", max_length=30)


class AllocationIn(BaseModel):
    pay_item_id: str | None = None
    standard_hours: Decimal | None = Field(default=None, ge=0)
    standard_amount: Decimal | None = Field(default=None, ge=0)
    standard_percent: Decimal | None = Field(default=None, ge=0, le=100)


class LeaveAdjustmentIn(BaseModel):
    leave_type: str
    hours: Decimal                    # positive adds, negative takes away
    effective_date: date
    kind: str = "adjustment"          # adjustment | carry_over
    note: str = Field(default="", max_length=200)


class HistoryEntryIn(BaseModel):
    pay_item_id: str
    hours: Decimal = Field(default=Decimal("0"), ge=0)
    amount: Decimal = Field(default=Decimal("0"))


class HistoryIn(BaseModel):
    month: date
    entries: list[HistoryEntryIn]


class PreviewLineIn(BaseModel):
    code: str = "ORD"
    category: str = "gross"
    amount: Decimal = Field(ge=0)
    taxable: bool = True
    is_ote: bool = True
    hours: Decimal = Field(default=Decimal("0"), ge=0)


class PreviewIn(BaseModel):
    employee_id: str
    payment_date: date
    period: str | None = None
    lines: list[PreviewLineIn]
    # Qualifying earnings already paid in the cap period: this quarter for pay
    # dates to 30 June 2026, this financial year from 1 July 2026.
    ote_to_date: Decimal = Field(default=Decimal("0"), ge=0)


def _check_pay_item(data: dict) -> None:
    _choice(data.get("category"), PAY_ITEM_CATEGORIES, "category")
    _choice(data.get("kind"), PAY_ITEM_KINDS, "kind")
    _choice(data.get("wage_basis"), {"salary": 1, "hourly": 1}, "wage_basis")
    _choice(data.get("calc_method"), {"fixed": 1, "percent": 1}, "calc_method")
    if data.get("leave_type"):
        _choice(data["leave_type"], LEAVE_TYPES, "leave_type")
    if data.get("super_type"):
        _choice(data["super_type"], SUPER_TYPES, "super_type")


# ── lookups ───────────────────────────────────────────────────────────────────

async def _employee(session: AsyncSession, company_id, employee_id: str) -> Employee:
    e = (await session.execute(select(Employee).where(
        Employee.id == _as_uuid(employee_id), Employee.company_id == company_id))).scalar_one_or_none()
    if e is None:
        raise HTTPException(404, "Employee not found")
    return e


async def _settings(session: AsyncSession, company_id) -> PayrollSettings | None:
    return (await session.execute(select(PayrollSettings).where(
        PayrollSettings.company_id == company_id))).scalar_one_or_none()


async def _apply_employee(session: AsyncSession, company_id, e: Employee, body: EmployeeIn) -> None:
    data = body.model_dump(exclude_unset=True)
    _choice(data.get("employment_basis"), EMPLOYMENT_BASIS, "employment_basis")
    _choice(data.get("income_type"), INCOME_TYPES, "income_type")
    _choice(data.get("residency"), RESIDENCY, "residency")
    _choice(data.get("medicare_variation"), MEDICARE, "medicare_variation")
    _choice(data.get("tfn_status"), TFN_STATUS, "tfn_status")
    if "pay_frequency" in data:
        _choice(data["pay_frequency"], dict.fromkeys(PERIODS), "pay_frequency")
    if "rate_unit" in data:
        _choice(data["rate_unit"], {"hour": 1, "annual": 1}, "rate_unit")
    _choice(data.get("employment_category"), {"permanent": 1, "temporary": 1}, "employment_category")
    _choice(data.get("payslip_delivery"), {"email": 1, "print": 1, "none": 1}, "payslip_delivery")
    if data.get("payslip_delivery") == "email" and "payslip_email" in data and not data["payslip_email"]:
        data["payslip_email"] = data.get("email") or e.email or ""
    if data.get("super_fund_abn") and not valid_abn(data["super_fund_abn"]):
        raise HTTPException(422, "super_fund_abn is not a valid ABN")
    tfn = data.pop("tfn", None)
    if tfn is not None:
        if not valid_tfn(tfn):
            raise HTTPException(422, "That is not a valid tax file number")
        e.tfn_cipher = await vault.encrypt(session, company_id, _digits(tfn))
        e.tfn_last3 = vault.last3(tfn)
        e.tfn_status = "provided"
        data.pop("tfn_status", None)
    elif data.get("tfn_status") and data["tfn_status"] != "provided":
        e.tfn_cipher, e.tfn_last3 = None, ""
    elif data.get("tfn_status") == "provided" and not e.tfn_cipher:
        raise HTTPException(422, "Enter the tax file number to mark it provided")
    account = data.pop("bank_account", None)
    if account is not None:
        if not re.fullmatch(r"\d{5,9}", _digits(account)):
            raise HTTPException(422, "A bank account number is 5 to 9 digits")
        e.bank_account_cipher = await vault.encrypt(session, company_id, _digits(account))
        e.bank_account_last3 = vault.last3(account)
    if "super_fund_abn" in data:
        data["super_fund_abn"] = _digits(data["super_fund_abn"] or "")
    for key, value in data.items():
        setattr(e, key, value)


def serialize_result(r: pay_calc.PayResult) -> dict:
    return {
        "gross": str(r.gross), "taxable_gross": str(r.taxable_gross), "payg": str(r.payg),
        "deductions": str(r.deductions), "net": str(r.net),
        "super_guarantee": str(r.super_guarantee.guarantee),
        "super_ote_counted": str(r.super_guarantee.ote_counted),
        "super_capped": r.super_guarantee.capped,
        "super_cap_period": r.super_guarantee.base_period,
        "salary_sacrifice_super": str(r.salary_sacrifice_super),
        "annual_leave_hours": str(r.leave.annual_hours),
        "personal_leave_hours": str(r.leave.personal_hours),
        "table_year": r.table_year, "table_status": r.table_status, "warnings": r.warnings,
    }


# ── routes ────────────────────────────────────────────────────────────────────

@router.get("/settings")
async def get_settings(company_id=Depends(get_current_company_id),
                       session: AsyncSession = Depends(get_session)):
    return serialize_settings(await _settings(session, company_id))


@router.put("/settings")
async def put_settings(body: SettingsIn, company_id=Depends(get_current_company_id),
                       session: AsyncSession = Depends(get_session)):
    data = body.model_dump(exclude_unset=True)
    if data.get("abn"):
        if not valid_abn(data["abn"]):
            raise HTTPException(422, "That is not a valid ABN")
        data["abn"] = _digits(data["abn"])
    if "default_pay_frequency" in data:
        _choice(data["default_pay_frequency"], dict.fromkeys(PERIODS), "default_pay_frequency")
    unknown = set(data.get("gl_accounts") or {}) - set(journal.DEFAULT_ACCOUNTS)
    if unknown:
        raise HTTPException(422, f"gl_accounts keys must be among: {', '.join(journal.DEFAULT_ACCOUNTS)}")
    if data.get("aba_bank_code"):
        data["aba_bank_code"] = data["aba_bank_code"].upper()
    row = await _settings(session, company_id)
    if row is None:
        row = PayrollSettings(company_id=company_id)
        session.add(row)
    for key, value in data.items():
        setattr(row, key, value)
    await session.commit()
    return serialize_settings(row)


@router.get("/employees")
async def list_employees(show: str | None = None, company_id=Depends(get_current_company_id),
                         session: AsyncSession = Depends(get_session)):
    stmt = select(Employee).where(Employee.company_id == company_id)
    stmt = stmt.where(Employee.archived_at.is_not(None) if show == "archived"
                      else Employee.archived_at.is_(None))
    rows = (await session.execute(stmt.order_by(Employee.last_name, Employee.first_name))).scalars()
    items = [serialize_employee(e) for e in rows]
    return {"items": items, "total": len(items)}


@router.post("/employees", status_code=201)
async def create_employee(body: EmployeeIn, company_id=Depends(get_current_company_id),
                          session: AsyncSession = Depends(get_session)):
    e = Employee(company_id=company_id, first_name="", last_name="")
    session.add(e)
    await _apply_employee(session, company_id, e, body)
    await session.flush()
    await defaults.allocate_defaults(session, company_id, e)
    await session.commit()
    return serialize_employee(e)


@router.get("/employees/{employee_id}")
async def get_employee(employee_id: str, company_id=Depends(get_current_company_id),
                       session: AsyncSession = Depends(get_session)):
    return serialize_employee(await _employee(session, company_id, employee_id))


@router.patch("/employees/{employee_id}")
async def patch_employee(employee_id: str, body: EmployeeIn,
                         company_id=Depends(get_current_company_id),
                         session: AsyncSession = Depends(get_session)):
    e = await _employee(session, company_id, employee_id)
    await _apply_employee(session, company_id, e, body)
    await session.commit()
    return serialize_employee(e)


@router.post("/employees/{employee_id}/archive")
async def archive_employee(employee_id: str, company_id=Depends(get_current_company_id),
                           session: AsyncSession = Depends(get_session)):
    e = await _employee(session, company_id, employee_id)
    e.archived_at = e.archived_at or datetime.now(timezone.utc)
    await session.commit()
    return serialize_employee(e)


@router.post("/employees/{employee_id}/restore")
async def restore_employee(employee_id: str, company_id=Depends(get_current_company_id),
                           session: AsyncSession = Depends(get_session)):
    e = await _employee(session, company_id, employee_id)
    e.archived_at = None
    await session.commit()
    return serialize_employee(e)


@router.get("/pay-items")
async def list_pay_items(show: str | None = None, company_id=Depends(get_current_company_id),
                         session: AsyncSession = Depends(get_session)):
    await defaults.ensure_default_items(session, company_id)
    await session.commit()
    archived = PayItem.archived_at.is_not(None) if show == "archived" else PayItem.archived_at.is_(None)
    rows = (await session.execute(select(PayItem).where(
        PayItem.company_id == company_id, archived).order_by(PayItem.code))).scalars()
    items = [serialize_pay_item(p) for p in rows]
    return {"items": items, "total": len(items)}


@router.post("/pay-items", status_code=201)
async def create_pay_item(body: PayItemIn, company_id=Depends(get_current_company_id),
                          session: AsyncSession = Depends(get_session)):
    _check_pay_item(body.model_dump())
    await defaults.ensure_default_items(session, company_id)   # a new code never takes a starter's
    exists = (await session.execute(select(PayItem.id).where(
        PayItem.company_id == company_id, PayItem.code == body.code))).first()
    if exists:
        raise HTTPException(409, f"A pay item with code {body.code} already exists")
    p = PayItem(company_id=company_id, **body.model_dump())
    session.add(p)
    await session.commit()
    return serialize_pay_item(p)


@router.get("/tax-tables")
async def tax_tables():
    """The shipped tax tables: which years they cover and whether they are verified."""
    return {"items": [{"financial_year": t.financial_year, "effective_from": t.effective_from.isoformat(),
                       "effective_to": t.effective_to.isoformat(), "status": t.status,
                       "sg_rate": str(t.sg_rate) if t.sg_rate is not None else None,
                       "max_contribution_base": (str(t.max_contribution_base)
                                                 if t.max_contribution_base is not None else None),
                       "base_period": t.base_period} for t in TABLES]}


@router.post("/preview")
async def preview_pay(body: PreviewIn, company_id=Depends(get_current_company_id),
                      session: AsyncSession = Depends(get_session)):
    """Gross to net for one employee, without saving anything. Previews may use an
    unverified table; the result's warnings say so."""
    e = await _employee(session, company_id, body.employee_id)
    period = body.period or e.pay_frequency
    if period not in PERIODS:
        raise HTTPException(422, f"period must be one of: {', '.join(PERIODS)}")
    for line in body.lines:
        _choice(line.category, PAY_ITEM_CATEGORIES, "category")
    try:
        table = table_for(body.payment_date, TABLES, require_verified=False)
        result = pay_calc.calculate(
            [pay_calc.PayLine(**l.model_dump()) for l in body.lines], period=period,
            profile=profile_of(e), employment_basis=e.employment_basis, table=table,
            ote_to_date=body.ote_to_date)
    except (TableError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from None
    return serialize_result(result)


# ── pay item settings ─────────────────────────────────────────────────────────

async def _pay_item(session: AsyncSession, company_id, item_id: str) -> PayItem:
    try:
        iid = uuid.UUID(str(item_id))
    except (ValueError, TypeError):
        raise HTTPException(404, "Pay item not found") from None
    item = (await session.execute(select(PayItem).where(
        PayItem.id == iid, PayItem.company_id == company_id))).scalar_one_or_none()
    if item is None:
        raise HTTPException(404, "Pay item not found")
    return item


@router.get("/pay-items/{item_id}")
async def get_pay_item(item_id: str, company_id=Depends(get_current_company_id),
                       session: AsyncSession = Depends(get_session)):
    return serialize_pay_item(await _pay_item(session, company_id, item_id))


@router.patch("/pay-items/{item_id}")
async def patch_pay_item(item_id: str, body: dict, company_id=Depends(get_current_company_id),
                         session: AsyncSession = Depends(get_session)):
    item = await _pay_item(session, company_id, item_id)
    allowed = set(PayItemIn.model_fields) - {"code"}
    if item.code in defaults.SYSTEM_CODES:
        # Base pay, PAYG and the super guarantee are worked out by the module: only
        # their name, accounts and STP sub-type may change.
        allowed = {"name", "payslip_name", "gl_account", "liability_account", "stp_subtype"}
        locked = sorted(set(body) - allowed - {k for k, v in body.items()
                                                if v == serialize_pay_item(item).get(k)})
        if locked:
            raise HTTPException(409, f"{item.name} is calculated automatically; only its name, "
                                     f"accounts and STP sub-type can change (not {', '.join(locked)})")
        body = {k: v for k, v in body.items() if k in allowed}
    unknown = set(body) - allowed
    if unknown:
        raise HTTPException(422, f"Unknown fields: {', '.join(sorted(unknown))}")
    data = PayItemIn(**{**serialize_pay_item(item), **body}).model_dump()
    _check_pay_item(data)
    for key in body:
        setattr(item, key, data[key])
    await session.commit()
    return serialize_pay_item(item)


@router.post("/pay-items/{item_id}/archive")
async def archive_pay_item(item_id: str, company_id=Depends(get_current_company_id),
                           session: AsyncSession = Depends(get_session)):
    item = await _pay_item(session, company_id, item_id)
    if item.code in defaults.SYSTEM_CODES:
        raise HTTPException(409, f"{item.name} is calculated automatically for every employee "
                                 "and cannot be archived")
    item.archived_at = item.archived_at or datetime.now(timezone.utc)
    await session.commit()
    return serialize_pay_item(item)


@router.post("/pay-items/{item_id}/restore")
async def restore_pay_item(item_id: str, company_id=Depends(get_current_company_id),
                           session: AsyncSession = Depends(get_session)):
    item = await _pay_item(session, company_id, item_id)
    item.archived_at = None
    await session.commit()
    return serialize_pay_item(item)


# ── an employee's pay items (allocation and standard pay) ─────────────────────

def serialize_allocation(a: EmployeePayItem, item: PayItem) -> dict:
    return {"id": str(a.id), "pay_item": serialize_pay_item(item),
            "standard_hours": float(a.standard_hours or 0),
            "standard_amount": float(a.standard_amount or 0),
            "standard_percent": float(a.standard_percent or 0)}


async def _allocations(session: AsyncSession, employee: Employee) -> list[dict]:
    rows = (await session.execute(
        select(EmployeePayItem, PayItem).join(PayItem, PayItem.id == EmployeePayItem.pay_item_id)
        .where(EmployeePayItem.employee_id == employee.id)
        .order_by(EmployeePayItem.position))).all()
    return [serialize_allocation(a, item) for a, item in rows]


@router.get("/employees/{employee_id}/pay-items")
async def list_employee_items(employee_id: str, company_id=Depends(get_current_company_id),
                              session: AsyncSession = Depends(get_session)):
    e = await _employee(session, company_id, employee_id)
    items = await _allocations(session, e)
    return {"items": items, "total": len(items)}


@router.post("/employees/{employee_id}/pay-items", status_code=201)
async def allocate_item(employee_id: str, body: AllocationIn,
                        company_id=Depends(get_current_company_id),
                        session: AsyncSession = Depends(get_session)):
    e = await _employee(session, company_id, employee_id)
    item = await _pay_item(session, company_id, body.pay_item_id or "")
    exists = (await session.execute(select(EmployeePayItem.id).where(
        EmployeePayItem.employee_id == e.id, EmployeePayItem.pay_item_id == item.id))).first()
    if exists:
        raise HTTPException(409, f"{item.name} is already allocated to {e.display_name}")
    count = len(await _allocations(session, e))
    session.add(EmployeePayItem(
        company_id=company_id, employee_id=e.id, pay_item_id=item.id, position=count,
        standard_hours=body.standard_hours or 0, standard_amount=body.standard_amount or 0,
        standard_percent=body.standard_percent or 0))
    await session.commit()
    items = await _allocations(session, e)
    return {"items": items, "total": len(items)}


async def _allocation(session: AsyncSession, e: Employee, allocation_id: str) -> EmployeePayItem:
    try:
        aid = uuid.UUID(str(allocation_id))
    except (ValueError, TypeError):
        raise HTTPException(404, "Allocated pay item not found") from None
    a = (await session.execute(select(EmployeePayItem).where(
        EmployeePayItem.id == aid, EmployeePayItem.employee_id == e.id))).scalar_one_or_none()
    if a is None:
        raise HTTPException(404, "Allocated pay item not found")
    return a


@router.patch("/employees/{employee_id}/pay-items/{allocation_id}")
async def update_allocation(employee_id: str, allocation_id: str, body: AllocationIn,
                            company_id=Depends(get_current_company_id),
                            session: AsyncSession = Depends(get_session)):
    e = await _employee(session, company_id, employee_id)
    a = await _allocation(session, e, allocation_id)
    data = body.model_dump(exclude_unset=True, exclude={"pay_item_id"})
    for key, value in data.items():
        setattr(a, key, value or 0)
    await session.commit()
    items = await _allocations(session, e)
    return {"items": items, "total": len(items)}


@router.delete("/employees/{employee_id}/pay-items/{allocation_id}")
async def remove_allocation(employee_id: str, allocation_id: str,
                            company_id=Depends(get_current_company_id),
                            session: AsyncSession = Depends(get_session)):
    e = await _employee(session, company_id, employee_id)
    a = await _allocation(session, e, allocation_id)
    await session.delete(a)
    await session.commit()
    items = await _allocations(session, e)
    return {"items": items, "total": len(items)}


@router.get("/employees/{employee_id}/standard-pay")
async def standard_pay(employee_id: str, payment_date: date | None = None,
                       company_id=Depends(get_current_company_id),
                       session: AsyncSession = Depends(get_session)):
    """The employee's standard pay for one period, calculated, without saving."""
    e = await _employee(session, company_id, employee_id)
    paid = payment_date or date.today()
    lines = await payrun.standard_lines(session, company_id, e, e.pay_frequency)
    try:
        table = table_for(paid, TABLES, require_verified=False)
        result = pay_calc.calculate(
            [pay_calc.PayLine(l["code"], l["category"], Decimal(l["amount"]), l["taxable"],
                              l["is_ote"], Decimal(l["hours"]), kind=l["kind"],
                              leave_type=l["leave_type"], super_type=l["super_type"],
                              percent=Decimal(l["percent"])) for l in lines],
            period=e.pay_frequency, profile=profile_of(e), employment_basis=e.employment_basis,
            table=table, age=age_on(e.date_of_birth, paid))
    except (TableError, ValueError) as exc:
        return {"lines": [_plain_line(l) for l in lines], "result": None, "error": str(exc)}
    worked = {i: w.amount for i, w in enumerate(result.lines)}
    return {"lines": [{**_plain_line(l), "amount": _d(worked.get(i, l["amount"]))}
                      for i, l in enumerate(lines)],
            "result": serialize_result(result), "error": ""}


def _plain_line(l: dict) -> dict:
    return {"code": l["code"], "name": l["name"], "kind": l["kind"], "category": l["category"],
            "hours": _hours(l["hours"]), "rate": _hours(l["rate"]), "amount": _d(l["amount"]),
            "percent": _hours(l["percent"])}


# ── leave ─────────────────────────────────────────────────────────────────────

@router.get("/employees/{employee_id}/leave")
async def leave(employee_id: str, as_of: date | None = None,
                company_id=Depends(get_current_company_id),
                session: AsyncSession = Depends(get_session)):
    e = await _employee(session, company_id, employee_id)
    on = as_of or date.today()
    found = await balances.leave_balances(session, e.id, on)
    adjustments = list((await session.execute(
        select(LeaveAdjustment).where(LeaveAdjustment.employee_id == e.id)
        .order_by(LeaveAdjustment.effective_date.desc()))).scalars())
    return {"as_of": on.isoformat(),
            "balances": [{"leave_type": k, "name": LEAVE_TYPES[k],
                          **{f: str(v) for f, v in found[k].items()}} for k in found],
            "adjustments": [{"id": str(a.id), "leave_type": a.leave_type, "kind": a.kind,
                             "hours": str(a.hours), "effective_date": a.effective_date.isoformat(),
                             "note": a.note} for a in adjustments]}


@router.post("/employees/{employee_id}/leave-adjustments", status_code=201)
async def adjust_leave(employee_id: str, body: LeaveAdjustmentIn,
                       company_id=Depends(get_current_company_id),
                       session: AsyncSession = Depends(get_session)):
    e = await _employee(session, company_id, employee_id)
    _choice(body.leave_type, {"annual": 1, "personal": 1}, "leave_type")
    _choice(body.kind, {"adjustment": 1, "carry_over": 1}, "kind")
    if body.hours == 0:
        raise HTTPException(422, "Enter the hours to add (positive) or take away (negative)")
    session.add(LeaveAdjustment(company_id=company_id, employee_id=e.id, **body.model_dump()))
    await session.commit()
    return await leave(employee_id, None, company_id, session)


# ── pay history (opening year-to-date) ────────────────────────────────────────

@router.get("/employees/{employee_id}/pay-history")
async def pay_history(employee_id: str, month: date | None = None,
                      company_id=Depends(get_current_company_id),
                      session: AsyncSession = Depends(get_session)):
    e = await _employee(session, company_id, employee_id)
    m = (month or date.today()).replace(day=1)
    rows = {r.pay_item_id: r for r in (await session.execute(select(PayHistory).where(
        PayHistory.employee_id == e.id, PayHistory.month == m))).scalars()}
    allocated = await _allocations(session, e)
    entries = [{"pay_item": a["pay_item"],
                "hours": str(rows[uuid.UUID(a["pay_item"]["id"])].hours)
                if uuid.UUID(a["pay_item"]["id"]) in rows else "0",
                "amount": _d(rows[uuid.UUID(a["pay_item"]["id"])].amount)
                if uuid.UUID(a["pay_item"]["id"]) in rows else "0.00"} for a in allocated]
    ytd = await balances.year_to_date(session, e.id, date(payrun.fy_start(m).year + 1, 6, 30))
    return {"month": m.isoformat(), "entries": entries,
            "year_to_date": {k: _d(v) for k, v in ytd.items()}}


@router.put("/employees/{employee_id}/pay-history")
async def save_pay_history(employee_id: str, body: HistoryIn,
                           company_id=Depends(get_current_company_id),
                           session: AsyncSession = Depends(get_session)):
    e = await _employee(session, company_id, employee_id)
    m = body.month.replace(day=1)
    for entry in body.entries:
        item = await _pay_item(session, company_id, entry.pay_item_id)
        row = (await session.execute(select(PayHistory).where(
            PayHistory.employee_id == e.id, PayHistory.pay_item_id == item.id,
            PayHistory.month == m))).scalar_one_or_none()
        if not entry.amount and not entry.hours:
            if row is not None:
                await session.delete(row)
            continue
        if row is None:
            row = PayHistory(company_id=company_id, employee_id=e.id, pay_item_id=item.id, month=m)
            session.add(row)
        row.hours, row.amount = entry.hours, entry.amount
    await session.commit()
    return await pay_history(employee_id, m, company_id, session)


# ── pay runs ──────────────────────────────────────────────────────────────────

class PayRunIn(BaseModel):
    period: str
    period_start: date
    period_end: date
    payment_date: date
    employee_ids: list[str] | None = None


class LineIn(BaseModel):
    pay_item_id: str | None = None   # build the line from a pay item (its rules and accounts)
    code: str = Field(default="ADJ", min_length=1, max_length=30)
    name: str = Field(default="", max_length=200)
    category: str = "gross"
    hours: Decimal = Field(default=Decimal("0"), ge=0)
    rate: Decimal = Field(default=Decimal("0"), ge=0)
    amount: Decimal | None = Field(default=None, ge=0)
    percent: Decimal | None = Field(default=None, ge=0, le=100)
    taxable: bool = True
    is_ote: bool = True
    gl_account: str = Field(default="", max_length=30)


def _d(value) -> str:
    return str(Decimal(value or 0).quantize(Decimal("0.01")))


def _hours(value) -> str:
    return format(Decimal(value or 0).quantize(Decimal("0.0001")), "f")


def serialize_line(l: PayslipLine) -> dict:
    return {"id": str(l.id), "code": l.code, "name": l.name, "category": l.category,
            "hours": str(Decimal(l.hours or 0).normalize()), "rate": str(Decimal(l.rate or 0).normalize()),
            "amount": _d(l.amount), "taxable": l.taxable, "is_ote": l.is_ote, "gl_account": l.gl_account,
            "kind": l.kind, "leave_type": l.leave_type, "super_type": l.super_type,
            "percent": str(Decimal(l.percent or 0).normalize()),
            "liability_account": l.liability_account, "auto": l.auto,
            "pay_item_id": str(l.pay_item_id) if l.pay_item_id else None}


SLIP_MONEY = ("employer_super_extra", "employer_expenses",
              "gross", "taxable_gross", "payg", "deductions", "salary_sacrifice_super",
              "salary_sacrifice_other", "net", "ote", "super_guarantee")


def _slip_money(slip: Payslip) -> dict:
    """The payslip's money fields, named one by one."""
    return {"gross": slip.gross, "taxable_gross": slip.taxable_gross, "payg": slip.payg,
            "deductions": slip.deductions, "salary_sacrifice_super": slip.salary_sacrifice_super,
            "salary_sacrifice_other": slip.salary_sacrifice_other, "net": slip.net, "ote": slip.ote,
            "super_guarantee": slip.super_guarantee, "employer_super_extra": slip.employer_super_extra,
            "employer_expenses": slip.employer_expenses}


def serialize_slip(slip: Payslip, lines: list[PayslipLine] | None = None) -> dict:
    out = {"id": str(slip.id), "employee_id": str(slip.employee_id), "name": slip.snapshot.get("name", ""),
           "snapshot": slip.snapshot, "error": slip.error, "warnings": slip.warnings or [],
           "annual_leave_hours": _hours(slip.annual_leave_hours),
           "personal_leave_hours": _hours(slip.personal_leave_hours),
           "annual_leave_taken": _hours(slip.annual_leave_taken),
           "personal_leave_taken": _hours(slip.personal_leave_taken),
           **{f: _d(v) for f, v in _slip_money(slip).items()}}
    if lines is not None:
        out["lines"] = [serialize_line(l) for l in lines]
    return out


def serialize_run(run: PayRun, slips: list[Payslip]) -> dict:
    money = [_slip_money(s) for s in slips]
    totals = {f: _d(sum((Decimal(m[f] or 0) for m in money), Decimal("0"))) for f in SLIP_MONEY}
    return {"id": str(run.id), "period": run.period, "period_start": run.period_start.isoformat(),
            "period_end": run.period_end.isoformat(), "payment_date": run.payment_date.isoformat(),
            "status": run.status, "table_year": run.table_year, "table_status": run.table_status,
            "journal_id": run.journal_id, "employees": len(slips),
            "errors": sum(1 for s in slips if s.error), "totals": totals}


async def _run(session: AsyncSession, company_id, run_id: str) -> PayRun:
    try:
        rid = uuid.UUID(str(run_id))
    except (ValueError, TypeError):
        raise HTTPException(404, "Pay run not found") from None
    run = (await session.execute(select(PayRun).where(
        PayRun.id == rid, PayRun.company_id == company_id))).scalar_one_or_none()
    if run is None:
        raise HTTPException(404, "Pay run not found")
    return run


async def _slip(session: AsyncSession, run: PayRun, slip_id: str) -> Payslip:
    try:
        sid = uuid.UUID(str(slip_id))
    except (ValueError, TypeError):
        raise HTTPException(404, "Payslip not found") from None
    slip = (await session.execute(select(Payslip).where(
        Payslip.id == sid, Payslip.pay_run_id == run.id))).scalar_one_or_none()
    if slip is None:
        raise HTTPException(404, "Payslip not found")
    return slip


def _draft_only(run: PayRun) -> None:
    if run.status != "draft":
        raise HTTPException(409, f"This pay run is {run.status} and can no longer be changed. "
                                 "Make a correction in a new pay run.")


async def _detail(session: AsyncSession, run: PayRun) -> dict:
    slips = await payrun.payslips_of(session, run)
    slips.sort(key=lambda s: s.snapshot.get("name", ""))
    body = serialize_run(run, slips)
    body["payslips"] = [serialize_slip(s, await payrun.lines_of(session, s)) for s in slips]
    return body


@router.get("/pay-runs")
async def list_pay_runs(company_id=Depends(get_current_company_id),
                        session: AsyncSession = Depends(get_session)):
    runs = list((await session.execute(select(PayRun).where(
        PayRun.company_id == company_id, PayRun.status != "discarded")
        .order_by(PayRun.payment_date.desc(), PayRun.created_at.desc()))).scalars())
    items = [serialize_run(r, await payrun.payslips_of(session, r)) for r in runs]
    return {"items": items, "total": len(items)}


@router.post("/pay-runs", status_code=201)
async def create_pay_run(body: PayRunIn, company_id=Depends(get_current_company_id),
                         session: AsyncSession = Depends(get_session)):
    try:
        run = await payrun.create(session, company_id, period=body.period,
                                  period_start=body.period_start, period_end=body.period_end,
                                  payment_date=body.payment_date, employee_ids=body.employee_ids,
                                  tables=TABLES)
    except ValueError:
        raise HTTPException(404, "One or more employees were not found") from None
    except PayRunError as exc:
        raise HTTPException(exc.status, exc.detail) from None
    await session.commit()
    return await _detail(session, run)


@router.get("/pay-runs/{run_id}")
async def get_pay_run(run_id: str, company_id=Depends(get_current_company_id),
                      session: AsyncSession = Depends(get_session)):
    return await _detail(session, await _run(session, company_id, run_id))


@router.post("/pay-runs/{run_id}/payslips/{slip_id}/lines", status_code=201)
async def add_line(run_id: str, slip_id: str, body: LineIn, company_id=Depends(get_current_company_id),
                   session: AsyncSession = Depends(get_session)):
    run = await _run(session, company_id, run_id)
    _draft_only(run)
    slip = await _slip(session, run, slip_id)
    position = len(await payrun.lines_of(session, slip))
    if body.pay_item_id:
        item = await _pay_item(session, company_id, body.pay_item_id)
        if item.kind == "tax" or item.super_type == "sg":
            raise HTTPException(422, f"{item.name} is worked out automatically")
        employee = await session.get(Employee, slip.employee_id)
        data = payrun.line_from_item(item, employee, run.period, hours=body.hours,
                                     amount=body.amount or 0, percent=body.percent or 0,
                                     position=position)
        if body.name:
            data["name"] = body.name
        if item.kind == "wage" and employee.wage_gl_account and not data["gl_account"]:
            data["gl_account"] = employee.wage_gl_account
    else:
        _choice(body.category, PAY_ITEM_CATEGORIES, "category")
        data = body.model_dump(exclude={"pay_item_id"})
        data["percent"] = data["percent"] or 0
        if data["amount"] is None:
            data["amount"] = (body.hours * body.rate).quantize(Decimal("0.01"))
        data["kind"] = "deduction" if body.category == "deduction" else "wage"
        data["position"] = position
    session.add(PayslipLine(company_id=company_id, payslip_id=slip.id, **data))
    await session.flush()
    await payrun.recalculate(session, run, slip, TABLES, require_verified=False)
    await session.commit()
    return await _detail(session, run)


@router.patch("/pay-runs/{run_id}/payslips/{slip_id}/lines/{line_id}")
async def edit_line(run_id: str, slip_id: str, line_id: str, body: LineIn,
                    company_id=Depends(get_current_company_id),
                    session: AsyncSession = Depends(get_session)):
    run = await _run(session, company_id, run_id)
    _draft_only(run)
    slip = await _slip(session, run, slip_id)
    line = next((l for l in await payrun.lines_of(session, slip) if str(l.id) == line_id), None)
    if line is None:
        raise HTTPException(404, "Line not found")
    data = body.model_dump(exclude_unset=True, exclude={"pay_item_id"})
    if "category" in data:
        _choice(data["category"], PAY_ITEM_CATEGORIES, "category")
    if data.get("amount") is None and ("hours" in data or "rate" in data):
        data["amount"] = (Decimal(data.get("hours", line.hours)) * Decimal(data.get("rate", line.rate))
                          ).quantize(Decimal("0.01"))
    data = {k: v for k, v in data.items() if v is not None}
    for key, value in data.items():
        setattr(line, key, value)
    await session.flush()
    await payrun.recalculate(session, run, slip, TABLES, require_verified=False)
    await session.commit()
    return await _detail(session, run)


@router.delete("/pay-runs/{run_id}/payslips/{slip_id}/lines/{line_id}")
async def delete_line(run_id: str, slip_id: str, line_id: str,
                      company_id=Depends(get_current_company_id),
                      session: AsyncSession = Depends(get_session)):
    run = await _run(session, company_id, run_id)
    _draft_only(run)
    slip = await _slip(session, run, slip_id)
    line = next((l for l in await payrun.lines_of(session, slip) if str(l.id) == line_id), None)
    if line is None:
        raise HTTPException(404, "Line not found")
    await session.delete(line)
    await session.flush()
    await payrun.recalculate(session, run, slip, TABLES, require_verified=False)
    await session.commit()
    return await _detail(session, run)


@router.post("/pay-runs/{run_id}/discard")
async def discard_pay_run(run_id: str, company_id=Depends(get_current_company_id),
                          session: AsyncSession = Depends(get_session)):
    run = await _run(session, company_id, run_id)
    _draft_only(run)
    run.status = "discarded"
    await session.commit()
    return await _detail(session, run)


@router.post("/pay-runs/{run_id}/finalise")
async def finalise_pay_run(run_id: str, company_id=Depends(get_current_company_id),
                           session: AsyncSession = Depends(get_session)):
    run = await _run(session, company_id, run_id)
    try:
        await payrun.finalise(session, run, TABLES)
    except PayRunError as exc:
        await session.rollback()
        raise HTTPException(exc.status, exc.detail) from None
    await session.commit()
    return await _detail(session, run)


async def _journal_inputs(session: AsyncSession, run: PayRun) -> list[dict]:
    out = []
    for slip in await payrun.payslips_of(session, run):
        lines = await payrun.lines_of(session, slip)
        employee = await session.get(Employee, slip.employee_id)
        out.append({"lines": [{"category": l.category, "amount": Decimal(l.amount or 0),
                               "gl_account": l.gl_account, "kind": l.kind or "wage",
                               "super_type": l.super_type,
                               "liability_account": l.liability_account} for l in lines],
                    "wage_account": employee.wage_gl_account if employee else "",
                    **{f: Decimal(v or 0) for f, v in _slip_money(slip).items()}})
    return out


async def _account_codes(session: AsyncSession, company_id) -> dict[str, str]:
    """{purpose: code}: the defaults, the company's choices in settings, and the
    accounts set on the PAYG withholding and super guarantee pay items."""
    settings = await _settings(session, company_id)
    codes = journal.account_codes(settings.gl_accounts if settings else None)
    items = {i.code: i for i in (await session.execute(select(PayItem).where(
        PayItem.company_id == company_id, PayItem.code.in_(("PAYG", "SG"))))).scalars()}
    if items.get("PAYG") and items["PAYG"].liability_account:
        codes["paygw_payable"] = items["PAYG"].liability_account
    if items.get("SG") and items["SG"].gl_account:
        codes["super_expense"] = items["SG"].gl_account
    if items.get("SG") and items["SG"].liability_account:
        codes["super_payable"] = items["SG"].liability_account
    return codes


@router.get("/pay-runs/{run_id}/journal")
async def preview_journal(run_id: str, company_id=Depends(get_current_company_id),
                          session: AsyncSession = Depends(get_session)):
    """The journal this run posts (or posted), without posting it.

    The pay run page posts it: in Celerp's desktop app only the page side can
    reach the accounting API, so this returns everything posting needs - the
    entries, the idempotency token, and which accounts are default purposes
    (created when missing) and which must already exist."""
    run = await _run(session, company_id, run_id)
    codes = await _account_codes(session, company_id)
    postings = journal.pay_run_postings(await _journal_inputs(session, run), codes)
    used = {p.account for p in postings}
    defaults_used = {purpose: code for purpose, code in codes.items()
                     if code in used and code == journal.DEFAULT_ACCOUNTS[purpose][0]}
    return {"date": run.payment_date.isoformat(), "memo": _memo(run),
            "token": f"aupay:payrun:{run.id}", "status": run.status, "journal_id": run.journal_id,
            "default_accounts": defaults_used,
            "required_accounts": sorted(used - set(defaults_used.values())),
            "entries": [{"account": p.account, "debit": _d(p.debit), "credit": _d(p.credit)}
                        for p in postings]}


def _memo(run: PayRun) -> str:
    return (f"Payroll {run.period_start.isoformat()} to {run.period_end.isoformat()}, "
            f"paid {run.payment_date.isoformat()}")


class PostedIn(BaseModel):
    journal_id: str = Field(min_length=1, max_length=200)


@router.post("/pay-runs/{run_id}/posted")
async def mark_posted(run_id: str, body: PostedIn, company_id=Depends(get_current_company_id),
                      session: AsyncSession = Depends(get_session)):
    """Record the Celerp journal the pay run page posted for this run."""
    run = await _run(session, company_id, run_id)
    if run.status in ("posted", "paid"):
        return await _detail(session, run)
    if run.status != "finalised":
        raise HTTPException(409, "Finalise the pay run before posting it")
    run.journal_id = body.journal_id
    run.status = "posted"
    run.posted_at = datetime.now(timezone.utc)
    await session.commit()
    return await _detail(session, run)


@router.post("/pay-runs/{run_id}/mark-paid")
async def mark_paid(run_id: str, company_id=Depends(get_current_company_id),
                    session: AsyncSession = Depends(get_session)):
    run = await _run(session, company_id, run_id)
    if run.status == "paid":
        return await _detail(session, run)
    if run.status != "posted":
        raise HTTPException(409, "Post the pay run to the ledger before marking it paid")
    run.status = "paid"
    run.paid_at = datetime.now(timezone.utc)
    await session.commit()
    return await _detail(session, run)


@router.get("/pay-runs/{run_id}/aba")
async def aba_file(run_id: str, balance: bool = False, company_id=Depends(get_current_company_id),
                   session: AsyncSession = Depends(get_session)):
    """The bank file for the run's net pay. Decrypts account numbers to write it."""
    run = await _run(session, company_id, run_id)
    if run.status not in ("finalised", "posted", "paid"):
        raise HTTPException(409, "Finalise the pay run before making its bank file")
    s = await _settings(session, company_id)
    if s is None:
        raise HTTPException(422, "Set up payroll settings, including the payer's bank details, first")
    payer = aba.Payer(s.aba_bank_code, s.aba_user_name or s.payer_name, s.aba_user_id, s.aba_bsb,
                      s.aba_account_number, s.aba_account_name)
    payments = []
    for slip in await payrun.payslips_of(session, run):
        if Decimal(slip.net or 0) <= 0:
            continue
        e = await session.get(Employee, slip.employee_id)
        if not e.bank_account_cipher or not e.bank_bsb:
            raise HTTPException(422, f"{e.display_name} has no bank account on record")
        try:
            number = await vault.decrypt(session, company_id, e.bank_account_cipher)
        except vault.VaultUnavailable as exc:
            raise HTTPException(409, f"{e.display_name}'s bank account cannot be read on this "
                                     f"installation ({exc}). Re-enter it.") from None
        payments.append(aba.Payment(e.bank_bsb, number, e.bank_account_name or e.display_name,
                                    Decimal(slip.net), f"PAY {run.payment_date:%d%m%y}"))
    try:
        content = aba.build(payer, payments, run.payment_date, balance=balance)
    except aba.AbaError as exc:
        raise HTTPException(422, str(exc)) from None
    name = f"payroll-{run.payment_date.isoformat()}.aba"
    return Response(content, media_type="text/plain",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/pay-runs/{run_id}/payslips/{slip_id}/pdf")
async def payslip_pdf_route(run_id: str, slip_id: str, company_id=Depends(get_current_company_id),
                            session: AsyncSession = Depends(get_session)):
    run = await _run(session, company_id, run_id)
    if run.status not in ("finalised", "posted", "paid"):
        raise HTTPException(409, "Payslips are issued once the pay run is finalised")
    slip = await _slip(session, run, slip_id)
    body = serialize_run(run, [slip])
    ytd = await balances.year_to_date(session, slip.employee_id, run.payment_date)
    if run.status not in LOCKED_STATUSES:
        ytd = {k: v + Decimal(_slip_money(slip).get(k) or 0) for k, v in ytd.items()}
    leave_now = await balances.leave_balances(session, slip.employee_id, run.payment_date)
    pdf = payslip_pdf.render(payer=serialize_settings(await _settings(session, company_id)),
                             run=body, slip=serialize_slip(slip),
                             lines=[serialize_line(l) for l in await payrun.lines_of(session, slip)],
                             ytd={k: _d(v) for k, v in ytd.items()},
                             leave_balances={k: str(v["total"]) for k, v in leave_now.items()})
    name = f"payslip-{run.payment_date.isoformat()}-{slip.snapshot.get('name', 'employee')}.pdf"
    safe = re.sub(r"[^A-Za-z0-9._-]", "-", name)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{safe}"'})


def setup_api_routes(app) -> None:
    """Entry point the module loader calls to register API routes."""
    app.include_router(router)
