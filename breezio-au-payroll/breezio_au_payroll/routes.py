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

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from celerp.db import get_session
from celerp.services.auth import get_current_company_id, get_current_user
from celerp.services.permissions import require_permission

from breezio_au_payroll import vault
from breezio_au_payroll.calc import pay as pay_calc
from breezio_au_payroll.calc.payg import PERIODS, TaxProfile
from breezio_au_payroll.calc.tables import TableError, load_tables, table_for
from breezio_au_payroll.models import (
    EMPLOYMENT_BASIS, INCOME_TYPES, MEDICARE, PAY_ITEM_CATEGORIES, RESIDENCY, TFN_STATUS,
    Employee, PayItem, PayrollSettings,
)

router = APIRouter(prefix="/api/payroll", tags=["payroll"],
                   dependencies=[Depends(get_current_user),
                                 require_permission("manage_accounting")])

TABLES = load_tables()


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
        "archived": e.archived_at is not None,
    }


def serialize_settings(s: PayrollSettings | None) -> dict:
    if s is None:
        return {"configured": False, "payer_name": "", "abn": "", "branch": "001", "bms_id": "",
                "default_pay_frequency": "fortnightly", "gl_accounts": {}}
    return {"configured": True, "payer_name": s.payer_name, "abn": s.abn, "branch": s.branch,
            "bms_id": s.bms_id, "default_pay_frequency": s.default_pay_frequency,
            "gl_accounts": s.gl_accounts or {}}


def serialize_pay_item(p: PayItem) -> dict:
    return {"id": str(p.id), "code": p.code, "name": p.name, "category": p.category,
            "stp_subtype": p.stp_subtype, "taxable": p.taxable, "is_ote": p.is_ote,
            "gl_account": p.gl_account, "archived": p.archived_at is not None}


# ── payloads ──────────────────────────────────────────────────────────────────

class SettingsIn(BaseModel):
    payer_name: str | None = Field(default=None, max_length=200)
    abn: str | None = None
    branch: str | None = Field(default=None, pattern=r"^\d{3}$")
    bms_id: str | None = Field(default=None, max_length=200)
    default_pay_frequency: str | None = None
    gl_accounts: dict[str, str] | None = None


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
    bank_bsb: str | None = Field(default=None, pattern=r"^\d{3}-?\d{3}$")
    bank_account: str | None = None              # write-only
    bank_account_name: str | None = Field(default=None, max_length=32)


class PayItemIn(BaseModel):
    code: str = Field(min_length=1, max_length=30)
    name: str = Field(min_length=1, max_length=200)
    category: str = "gross"
    stp_subtype: str = Field(default="", max_length=10)
    taxable: bool = True
    is_ote: bool = True
    gl_account: str = Field(default="", max_length=30)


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


def profile_of(e: Employee) -> TaxProfile:
    return TaxProfile(residency=e.residency, tax_free_threshold=e.tax_free_threshold,
                      medicare_variation=e.medicare_variation, tfn_status=e.tfn_status,
                      study_loan=e.study_loan)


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
async def list_pay_items(company_id=Depends(get_current_company_id),
                         session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(PayItem).where(
        PayItem.company_id == company_id, PayItem.archived_at.is_(None)).order_by(PayItem.code))).scalars()
    items = [serialize_pay_item(p) for p in rows]
    return {"items": items, "total": len(items)}


@router.post("/pay-items", status_code=201)
async def create_pay_item(body: PayItemIn, company_id=Depends(get_current_company_id),
                          session: AsyncSession = Depends(get_session)):
    _choice(body.category, PAY_ITEM_CATEGORIES, "category")
    exists = (await session.execute(select(PayItem.id).where(
        PayItem.company_id == company_id, PayItem.code == body.code))).first()
    if exists:
        raise HTTPException(409, f"A pay item with code {body.code} already exists")
    p = PayItem(company_id=company_id, **body.model_dump())
    session.add(p)
    await session.commit()
    return serialize_pay_item(p)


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


def setup_api_routes(app) -> None:
    """Entry point the module loader calls to register API routes."""
    app.include_router(router)
