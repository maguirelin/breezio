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

from breezio_au_payroll import aba, journal, ledger, payrun, payslip_pdf, vault
from breezio_au_payroll.calc import pay as pay_calc
from breezio_au_payroll.calc.payg import PERIODS
from breezio_au_payroll.calc.tables import TableError, load_tables, table_for
from breezio_au_payroll.models import (
    EMPLOYMENT_BASIS, INCOME_TYPES, MEDICARE, PAY_ITEM_CATEGORIES, RESIDENCY, TFN_STATUS,
    Employee, PayItem, PayrollSettings, PayRun, Payslip, PayslipLine,
)
from breezio_au_payroll.payrun import PayRunError, profile_of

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


# ── pay runs ──────────────────────────────────────────────────────────────────

class PayRunIn(BaseModel):
    period: str
    period_start: date
    period_end: date
    payment_date: date
    employee_ids: list[str] | None = None


class LineIn(BaseModel):
    code: str = Field(default="ADJ", min_length=1, max_length=30)
    name: str = Field(default="", max_length=200)
    category: str = "gross"
    hours: Decimal = Field(default=Decimal("0"), ge=0)
    rate: Decimal = Field(default=Decimal("0"), ge=0)
    amount: Decimal | None = Field(default=None, ge=0)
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
            "amount": _d(l.amount), "taxable": l.taxable, "is_ote": l.is_ote, "gl_account": l.gl_account}


SLIP_MONEY = ("gross", "taxable_gross", "payg", "deductions", "salary_sacrifice_super",
              "salary_sacrifice_other", "net", "ote", "super_guarantee")


def _slip_money(slip: Payslip) -> dict:
    """The payslip's money fields, named one by one."""
    return {"gross": slip.gross, "taxable_gross": slip.taxable_gross, "payg": slip.payg,
            "deductions": slip.deductions, "salary_sacrifice_super": slip.salary_sacrifice_super,
            "salary_sacrifice_other": slip.salary_sacrifice_other, "net": slip.net, "ote": slip.ote,
            "super_guarantee": slip.super_guarantee}


def serialize_slip(slip: Payslip, lines: list[PayslipLine] | None = None) -> dict:
    out = {"id": str(slip.id), "employee_id": str(slip.employee_id), "name": slip.snapshot.get("name", ""),
           "snapshot": slip.snapshot, "error": slip.error, "warnings": slip.warnings or [],
           "annual_leave_hours": _hours(slip.annual_leave_hours),
           "personal_leave_hours": _hours(slip.personal_leave_hours),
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
    _choice(body.category, PAY_ITEM_CATEGORIES, "category")
    data = body.model_dump()
    if data["amount"] is None:
        data["amount"] = (body.hours * body.rate).quantize(Decimal("0.01"))
    position = len(await payrun.lines_of(session, slip))
    session.add(PayslipLine(company_id=company_id, payslip_id=slip.id, position=position, **data))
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
    data = body.model_dump(exclude_unset=True)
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
        out.append({"lines": [{"category": l.category, "amount": Decimal(l.amount),
                               "gl_account": l.gl_account} for l in lines],
                    **{f: Decimal(v or 0) for f, v in _slip_money(slip).items()}})
    return out


@router.get("/pay-runs/{run_id}/journal")
async def preview_journal(run_id: str, company_id=Depends(get_current_company_id),
                          session: AsyncSession = Depends(get_session)):
    """The journal this run posts (or posted), without posting it."""
    run = await _run(session, company_id, run_id)
    settings = await _settings(session, company_id)
    codes = journal.account_codes(settings.gl_accounts if settings else None)
    postings = journal.pay_run_postings(await _journal_inputs(session, run), codes)
    return {"date": run.payment_date.isoformat(), "memo": _memo(run),
            "entries": [{"account": p.account, "debit": _d(p.debit), "credit": _d(p.credit)}
                        for p in postings]}


def _memo(run: PayRun) -> str:
    return (f"Payroll {run.period_start.isoformat()} to {run.period_end.isoformat()}, "
            f"paid {run.payment_date.isoformat()}")


@router.post("/pay-runs/{run_id}/post")
async def post_pay_run(run_id: str, request: Request, company_id=Depends(get_current_company_id),
                       session: AsyncSession = Depends(get_session)):
    """Post the finalised run's journal to Celerp's general ledger."""
    run = await _run(session, company_id, run_id)
    if run.status in ("posted", "paid"):
        return await _detail(session, run)
    if run.status != "finalised":
        raise HTTPException(409, "Finalise the pay run before posting it")
    settings = await _settings(session, company_id)
    codes = journal.account_codes(settings.gl_accounts if settings else None)
    inputs = await _journal_inputs(session, run)
    postings = journal.pay_run_postings(inputs, codes)
    line_accounts = {l["gl_account"] for slip in inputs for l in slip["lines"] if l["gl_account"]}
    try:
        await ledger.prepare_accounts(request, codes, line_accounts)
        run.journal_id = await ledger.post_journal(
            request, date=run.payment_date.isoformat(), memo=_memo(run),
            token=f"aupay:payrun:{run.id}", postings=postings)
    except ledger.LedgerError as exc:
        raise HTTPException(exc.status if exc.status >= 400 else 502, exc.detail) from None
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
    pdf = payslip_pdf.render(payer=serialize_settings(await _settings(session, company_id)),
                             run=body, slip=serialize_slip(slip),
                             lines=[serialize_line(l) for l in await payrun.lines_of(session, slip)])
    name = f"payslip-{run.payment_date.isoformat()}-{slip.snapshot.get('name', 'employee')}.pdf"
    safe = re.sub(r"[^A-Za-z0-9._-]", "-", name)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{safe}"'})


def setup_api_routes(app) -> None:
    """Entry point the module loader calls to register API routes."""
    app.include_router(router)
