# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""UI for breezio-au-payroll: employees (list and edit page) and pay runs.

Rendering is separate from fetching (`_list_view` takes plain data), every
fragment goes through `to_xml`, every class is one core already styles, and the
API is reached only through `api_request`. A list that cannot be loaded says so
instead of showing an empty list.
"""
from __future__ import annotations

import logging
from decimal import Decimal

from fasthtml.common import (
    A, Button, Div, Form, H3, Input, Label, Option, P, Script, Select, Span, Table, Tbody, Td,
    Th, Thead, Tr, to_xml,
)
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from celerp.modules.api import api_request
from celerp.services.permissions import role_has_permission
from ui.components.shell import base_shell, flash, page_header, toast_header
from ui.components.table import (
    ENHANCED_TABLE_JS, EMPTY, breadcrumbs, empty_state_cta, sortable_th, table_pager,
)
from ui.config import get_role

log = logging.getLogger(__name__)

API = "/api/payroll/employees"
CONTENT_ID = "payroll-content"
TABLE_ID = "payroll-table"
PERMISSION = "manage_accounting"
BASIS = {"F": "Full time", "P": "Part time", "C": "Casual", "L": "Labour hire",
         "V": "Voluntary agreement", "D": "Death beneficiary", "N": "Non-employee"}
LIST_ERROR = ("The employee list could not be loaded, so none of it is shown below. "
              "That is a connection problem, not an empty list.")


async def _call(request: Request, method: str, url: str, *, json: dict | None = None,
                params: dict | None = None) -> tuple[int, dict]:
    """One API call; status 0 means it never landed."""
    try:
        r = await api_request(request, method, url, json=json, params=params)
    except Exception as exc:  # noqa: BLE001 - any transport failure reads the same to the user
        log.warning("payroll: %s %s failed: %s", method, url, exc)
        return 0, {}
    try:
        payload = r.json()
    except ValueError:
        payload = {}
    return r.status_code, payload if isinstance(payload, dict) else {"items": payload}


async def _context(request: Request) -> tuple[dict, bool]:
    status, company = await _call(request, "GET", "/companies/me")
    if status != 200:
        return {}, False
    settings = company.get("settings") or {}
    return settings, role_has_permission(settings, get_role(request), PERMISSION)


def _money(value) -> str:
    return f"{float(value or 0):,.2f}"


def _rate(item: dict) -> str:
    if not item.get("pay_rate"):
        return EMPTY
    unit = "/hr" if item.get("rate_unit") == "hour" else "/yr"
    return f"{_money(item['pay_rate'])}{unit}"


def _row(item: dict) -> Tr:
    return Tr(
        Td(A(item["name"], href=f"/payroll/employees/{item['id']}")),
        Td(BASIS.get(item.get("employment_basis"), EMPTY)),
        Td((item.get("pay_frequency") or "").capitalize() or EMPTY),
        Td(_rate(item), cls="cell--number"),
        Td(item.get("tfn_masked") or "Not provided"),
        Td(item.get("start_date") or EMPTY),
    )


def _table(items: list[dict]) -> Table:
    head = Thead(Tr(
        sortable_th("Name", 0), sortable_th("Basis", 1), sortable_th("Pay frequency", 2),
        sortable_th("Rate", 3, right=True), Th("TFN"), sortable_th("Start date", 5, center=True),
    ))
    return Table(head, Tbody(*[_row(i) for i in items]), cls="data-table js-table",
                 id=TABLE_ID, **{"data-page-size": "25"})


def _content(items: list[dict], *, can_edit: bool, error: str | None = None) -> Div:
    if error:
        return Div(flash(error, kind="error"),
                   empty_state_cta("Could not load employees", "Retry", "/payroll"),
                   id=CONTENT_ID)
    if not items:
        return Div(empty_state_cta(
            "No employees yet",
            *(("Add employee", "/payroll/create-blank", True) if can_edit else ())),
            id=CONTENT_ID)
    return Div(_table(items), table_pager(TABLE_ID), id=CONTENT_ID)


def _list_view(items: list[dict], *, can_edit: bool, error: str | None = None,
               archived: bool = False) -> Div:
    actions = [A("Active employees" if archived else "Archived", cls="btn btn--sm btn--ghost",
                 href="/payroll" if archived else "/payroll?show=archived")]
    if can_edit:
        actions.append(Button("Add employee", type="button", cls="btn btn--primary",
                              hx_post="/payroll/create-blank", hx_swap="none"))
    return Div(
        breadcrumbs([("Payroll", None), ("Employees", None)]),
        page_header("Archived employees" if archived else "Employees", *actions),
        _content(items, can_edit=can_edit, error=error),
        Script(ENHANCED_TABLE_JS))


def setup_ui_routes(app) -> None:
    """Entry point the module loader calls to register UI pages."""

    @app.get("/payroll")
    async def payroll_page(request: Request):
        archived = request.query_params.get("show") == "archived"
        status, payload = await _call(request, "GET", API,
                                      params={"show": "archived"} if archived else None)
        if status == 401:
            return RedirectResponse("/login", status_code=302)
        if status == 403:
            return RedirectResponse("/dashboard", status_code=302)
        settings, can_edit = await _context(request)
        body = _list_view(payload.get("items", []), can_edit=can_edit,
                          error=None if status == 200 else LIST_ERROR, archived=archived)
        return await base_shell(body, title="Employees - Celerp", nav_active="payroll_employees",
                                request=request, company_settings=settings)

    @app.post("/payroll/create-blank")
    async def create_blank(request: Request):
        status, payload = await _call(request, "POST", API,
                                      json={"first_name": "New", "last_name": "employee"})
        if status == 401:
            return HTMLResponse("", status_code=401, headers={"HX-Redirect": "/login"})
        if status != 201:
            detail = payload.get("detail") if isinstance(payload.get("detail"), str) else ""
            return HTMLResponse("", status_code=status or 502, headers=toast_header(
                detail or "The employee could not be added", "error"))
        return HTMLResponse("", headers={"HX-Redirect": f"/payroll/employees/{payload['id']}"})

    @app.get("/payroll/content")
    async def payroll_content(request: Request):
        if request.headers.get("HX-Request") != "true":
            return RedirectResponse("/payroll", status_code=302)
        status, payload = await _call(request, "GET", API)
        if status == 401:
            return HTMLResponse("", status_code=401, headers={"HX-Redirect": "/login"})
        _settings, can_edit = await _context(request)
        block = _content(payload.get("items", []), can_edit=can_edit,
                         error=None if status == 200 else LIST_ERROR)
        return HTMLResponse(to_xml(block))

    _setup_employee_routes(app)
    _setup_pay_run_routes(app)


# ── employee edit page ────────────────────────────────────────────────────────

EMPLOYEE_FORM_ID = "payroll-employee-form"
CHOICES = {
    "employment_basis": list(BASIS.items()),
    "residency": [("resident", "Australian resident"), ("foreign", "Foreign resident"),
                  ("whm", "Working holiday maker")],
    "medicare_variation": [("none", "No variation"), ("half", "Half exemption"),
                           ("full", "Full exemption")],
    "tfn_status": [("provided", "Provided"), ("applied", "Applied for"),
                   ("under18", "Under 18, earning under the threshold"),
                   ("pensioner", "Pensioner"), ("not_provided", "Not provided")],
    "income_type": [("SAW", "Salary and wages"), ("CHP", "Closely held payee"),
                    ("IAA", "Inbound assignee to Australia"), ("WHM", "Working holiday maker"),
                    ("SWP", "Seasonal worker programme"), ("FEI", "Foreign employment income"),
                    ("JPD", "Joint petroleum development area"), ("VOL", "Voluntary agreement"),
                    ("LAB", "Labour hire"), ("OSP", "Other specified payments")],
    "pay_frequency": [(p, p.capitalize()) for p in ("weekly", "fortnightly", "monthly", "quarterly")],
    "rate_unit": [("hour", "Per hour"), ("annual", "Per year (salary)")],
}
# (section, [(field, label, kind)]); kind: text | date | number | select | check | secret
EMPLOYEE_SECTIONS = [
    ("Personal", [("first_name", "First name", "text"), ("last_name", "Last name", "text"),
                  ("email", "Email", "text"), ("date_of_birth", "Date of birth", "date"),
                  ("start_date", "Start date", "date"), ("end_date", "End date", "date")]),
    ("Tax", [("employment_basis", "Employment basis", "select"),
             ("residency", "Residency for tax", "select"),
             ("tax_free_threshold", "Claims the tax-free threshold", "check"),
             ("medicare_variation", "Medicare levy variation", "select"),
             ("study_loan", "Has a study or training support loan", "check"),
             ("tfn_status", "Tax file number", "select"),
             ("tfn", "TFN (leave blank to keep the one on file)", "secret"),
             ("income_type", "STP income type", "select"),
             ("country_code", "Country code (STP)", "text")]),
    ("Pay", [("pay_frequency", "Pay frequency", "select"), ("rate_unit", "Rate is", "select"),
             ("pay_rate", "Rate", "number"),
             ("ordinary_hours_per_week", "Ordinary hours per week", "number"),
             ("award_code", "Award code", "text"), ("classification", "Classification", "text")]),
    ("Superannuation", [("super_fund_usi", "Fund USI", "text"), ("super_fund_abn", "Fund ABN", "text"),
                        ("super_member_number", "Member number", "text")]),
    ("Bank", [("bank_bsb", "BSB", "text"),
              ("bank_account", "Account number (leave blank to keep the one on file)", "secret"),
              ("bank_account_name", "Account name", "text")]),
]
CHECKBOXES = [f for _s, fields in EMPLOYEE_SECTIONS for f, _l, k in fields if k == "check"]
EMPLOYEE_ERROR = "This employee could not be loaded, so none of their details are shown."


def _field(employee: dict, field: str, label: str, kind: str, *, can_edit: bool) -> Div:
    value = employee.get(field)
    disabled = {} if can_edit else {"disabled": True}
    if kind == "select":
        control = Select(*[Option(text, value=key, selected=key == value) for key, text in CHOICES[field]],
                         name=field, cls="form-input", aria_label=label, **disabled)
    elif kind == "check":
        return Div(Label(Input(type="checkbox", name=field, value="on", checked=bool(value), **disabled),
                         " ", label, cls="form-label--inline"), cls="form-group form-group--inline")
    elif kind == "secret":
        masked = employee.get("tfn_masked" if field == "tfn" else "bank_account_masked")
        control = Input(type="password", name=field, value="", autocomplete="off", cls="form-input",
                        placeholder=f"On file: {masked}" if masked else "Not on file",
                        aria_label=label, **disabled)
    else:
        attrs = {"step": "0.0001", "min": "0"} if kind == "number" else {}
        shown = "" if value is None else str(value)
        control = Input(type=kind, name=field, value=shown, cls="form-input", aria_label=label,
                        **attrs, **disabled)
    return Div(Label(label, cls="form-label"), control, cls="form-group")


def _employee_form(employee: dict, *, can_edit: bool) -> Form:
    sections = [Div(H3(title, cls="section-title"),
                    *[_field(employee, f, label, kind, can_edit=can_edit) for f, label, kind in fields],
                    cls="section-card")
                for title, fields in EMPLOYEE_SECTIONS]
    actions = (Div(Button("Save", type="submit", cls="btn btn--primary"), cls="form-actions")
               if can_edit else "")
    return Form(*sections, actions, id=EMPLOYEE_FORM_ID, cls="form-card",
                hx_post=f"/payroll/employees/{employee['id']}/save",
                hx_target=f"#{EMPLOYEE_FORM_ID}", hx_swap="outerHTML")


def _employee_view(employee: dict, *, can_edit: bool) -> Div:
    actions = []
    if can_edit:
        verb = "restore" if employee["archived"] else "archive"
        actions.append(Button(verb.capitalize(), type="button", cls="btn btn--sm btn--ghost",
                              hx_post=f"/payroll/employees/{employee['id']}/{verb}", hx_swap="none"))
    notices = [flash("This employee is archived and is left out of new pay runs.", kind="info")
               ] if employee["archived"] else []
    return Div(breadcrumbs([("Payroll", None), ("Employees", "/payroll"), (employee["name"], None)]),
               page_header(employee["name"], *actions), *notices,
               _employee_form(employee, can_edit=can_edit))


def _employee_body(form) -> dict:
    """The PATCH body from the submitted form. Blank secrets are left out, so the
    stored TFN and account number stay; blank dates are cleared."""
    body: dict = {}
    for _title, fields in EMPLOYEE_SECTIONS:
        for field, _label, kind in fields:
            raw = (form.get(field) or "").strip()
            if kind == "check":
                body[field] = raw == "on"
            elif kind == "secret":
                if raw:
                    body[field] = raw
            elif kind in ("date", "number"):
                body[field] = raw or None
            else:
                body[field] = raw
    body["country_code"] = body.get("country_code", "").upper() or "AU"
    if body.get("tfn"):
        body.pop("tfn_status", None)   # entering a TFN marks it provided
    for field in ("pay_rate", "ordinary_hours_per_week"):
        if body.get(field) is None:
            body.pop(field, None)
    return body


def _api_message(payload: dict, fallback: str) -> str:
    detail = payload.get("detail")
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list) and detail:                    # FastAPI validation shape
        first = detail[0]
        where = ".".join(str(x) for x in first.get("loc", [])[1:])
        return f"{where}: {first.get('msg', '')}" if where else str(first.get("msg", fallback))
    return fallback


def _setup_employee_routes(app) -> None:

    @app.get("/payroll/employees/{employee_id}")
    async def employee_page(request: Request, employee_id: str):
        status, employee = await _call(request, "GET", f"{API}/{employee_id}")
        if status == 401:
            return RedirectResponse("/login", status_code=302)
        if status in (403, 404):
            return RedirectResponse("/payroll", status_code=302)
        settings, can_edit = await _context(request)
        body = (_employee_view(employee, can_edit=can_edit) if status == 200 else
                Div(flash(EMPLOYEE_ERROR, kind="error"),
                    empty_state_cta("Could not load the employee", "Retry",
                                    f"/payroll/employees/{employee_id}")))
        return await base_shell(body, title="Employee - Celerp", nav_active="payroll_employees",
                                request=request, company_settings=settings)

    @app.post("/payroll/employees/{employee_id}/save")
    async def employee_save(request: Request, employee_id: str):
        body = _employee_body(await request.form())
        status, payload = await _call(request, "PATCH", f"{API}/{employee_id}", json=body)
        if status == 401:
            return HTMLResponse("", status_code=401, headers={"HX-Redirect": "/login"})
        if status != 200:
            # Not swapped: the form stays as the user typed it, and the toast says why.
            return HTMLResponse("", status_code=status or 502, headers=toast_header(
                _api_message(payload, "The employee could not be saved"), "error"))
        _settings, can_edit = await _context(request)
        return HTMLResponse(to_xml(_employee_form(payload, can_edit=can_edit)),
                            headers=toast_header(f"Saved {payload['name']}", "success"))

    @app.post("/payroll/employees/{employee_id}/{verb}")
    async def employee_archive(request: Request, employee_id: str, verb: str):
        if verb not in ("archive", "restore"):
            return HTMLResponse("", status_code=404)
        status, payload = await _call(request, "POST", f"{API}/{employee_id}/{verb}")
        if status != 200:
            return HTMLResponse("", status_code=status or 502, headers=toast_header(
                _api_message(payload, f"The employee could not be {verb}d"), "error"))
        return HTMLResponse("", headers={"HX-Redirect": f"/payroll/employees/{employee_id}"})


# ── pay runs ──────────────────────────────────────────────────────────────────

RUNS_API = "/api/payroll/pay-runs"
RUN_BADGE = {"draft": "badge--draft", "finalised": "badge--approved", "posted": "badge--booked",
             "paid": "badge--paid", "discarded": "badge--void"}
RUN_ACTIONS = {  # status: [(action, label, primary)]
    "draft": [("finalise", "Finalise", True), ("discard", "Discard", False)],
    "finalised": [("post", "Post to ledger", True)],
    "posted": [("mark-paid", "Mark paid", True)],
}
RUNS_ERROR = ("Pay runs could not be loaded, so none are shown below. "
              "That is a connection problem, not an empty list.")
CATEGORY_OPTIONS = [("gross", "Ordinary pay"), ("overtime", "Overtime"), ("allowance", "Allowance"),
                    ("bonus", "Bonus or commission"), ("paid_leave", "Paid leave"),
                    ("deduction", "Deduction (after tax)"),
                    ("salary_sacrifice_super", "Salary sacrifice to super"),
                    ("salary_sacrifice_other", "Salary sacrifice, other")]


def _badge(status: str) -> Span:
    return Span(status.capitalize(), cls=f"badge {RUN_BADGE.get(status, 'badge--neutral')}")


def _runs_table(items: list[dict]) -> Table:
    head = Thead(Tr(sortable_th("Payment date", 0, center=True), sortable_th("Period", 1),
                    sortable_th("Employees", 2, right=True), sortable_th("Gross", 3, right=True),
                    sortable_th("PAYG", 4, right=True), sortable_th("Net", 5, right=True),
                    sortable_th("Status", 6, center=True)))
    rows = [Tr(Td(A(r["payment_date"], href=f"/payroll/pay-runs/{r['id']}")),
               Td(f"{r['period'].capitalize()}, {r['period_start']} to {r['period_end']}"),
               Td(str(r["employees"]), cls="cell--number"),
               Td(_money(r["totals"]["gross"]), cls="cell--number"),
               Td(_money(r["totals"]["payg"]), cls="cell--number"),
               Td(_money(r["totals"]["net"]), cls="cell--number"),
               Td(_badge(r["status"]))) for r in items]
    return Table(head, Tbody(*rows), cls="data-table js-table", id="payroll-runs-table",
                 **{"data-page-size": "25"})


def _new_run_form() -> Form:
    def field(label, *control):
        return Div(Label(label, cls="form-label"), *control, cls="form-group")
    return Form(
        H3("New pay run", cls="section-title"),
        field("Pay frequency", Select(*[Option(p.capitalize(), value=p, selected=p == "fortnightly")
                                        for p in ("weekly", "fortnightly", "monthly", "quarterly")],
                                      name="period", cls="form-input", aria_label="Pay frequency")),
        field("Period start", Input(type="date", name="period_start", required=True, cls="form-input")),
        field("Period end", Input(type="date", name="period_end", required=True, cls="form-input")),
        field("Payment date", Input(type="date", name="payment_date", required=True, cls="form-input")),
        P("Everyone active on that pay frequency is included, with ordinary pay from their rate.",
          cls="form-hint"),
        Div(Button("Create draft", type="submit", cls="btn btn--primary"), cls="form-actions"),
        hx_post="/payroll/pay-runs/create", hx_swap="none", cls="form-card")


def _runs_view(items: list[dict], *, error: str | None = None) -> Div:
    if error:
        block = Div(flash(error, kind="error"),
                    empty_state_cta("Could not load pay runs", "Retry", "/payroll/pay-runs"))
    elif not items:
        block = empty_state_cta("No pay runs yet. Create the first one with the form above.")
    else:
        block = Div(_runs_table(items), table_pager("payroll-runs-table"))
    return Div(breadcrumbs([("Payroll", None), ("Pay runs", None)]),
               page_header("Pay runs"), _new_run_form(), block, Script(ENHANCED_TABLE_JS))


def _line_form(run_id: str, slips: list[dict]) -> Form:
    def field(label, *control):
        return Div(Label(label, cls="form-label"), *control, cls="form-group")
    return Form(
        H3("Add a pay line", cls="section-title"),
        field("Employee", Select(*[Option(s["name"], value=s["id"]) for s in slips],
                                 name="slip_id", cls="form-input", aria_label="Employee")),
        field("Type", Select(*[Option(label, value=value) for value, label in CATEGORY_OPTIONS],
                             name="category", cls="form-input", aria_label="Type")),
        field("Description", Input(type="text", name="name", cls="form-input", maxlength="200")),
        field("Hours", Input(type="number", name="hours", step="0.01", min="0", cls="form-input")),
        field("Rate", Input(type="number", name="rate", step="0.0001", min="0", cls="form-input")),
        field("Amount (leave blank for hours x rate)",
              Input(type="number", name="amount", step="0.01", min="0", cls="form-input")),
        Div(Button("Add line", type="submit", cls="btn btn--primary"), cls="form-actions"),
        hx_post=f"/payroll/pay-runs/{run_id}/lines", hx_swap="none", cls="form-card")


def _slips_table(run: dict) -> Table:
    locked = run["status"] in ("finalised", "posted", "paid")
    head = Thead(Tr(Th("Employee"), Th("Gross", cls="text-right"), Th("PAYG", cls="text-right"),
                    Th("Deductions", cls="text-right"), Th("Net", cls="text-right"),
                    Th("Super", cls="text-right"), Th("Notes"), Th("", cls="cell--actions")))
    rows = []
    for s in run["payslips"]:
        lines = ", ".join(f"{l['name'] or l['code']} {_money(l['amount'])}" for l in s["lines"])
        note = Span(s["error"], cls="text-danger") if s["error"] else Span(lines, cls="text-muted")
        pdf = (A("Payslip PDF", href=f"/payroll/pay-runs/{run['id']}/payslips/{s['id']}/pdf",
                 cls="btn btn--sm btn--ghost") if locked else "")
        rows.append(Tr(Td(s["name"]), Td(_money(s["gross"]), cls="cell--number"),
                       Td(_money(s["payg"]), cls="cell--number"),
                       Td(_money(Decimal(s["deductions"]) + Decimal(s["salary_sacrifice_super"])
                                 + Decimal(s["salary_sacrifice_other"])), cls="cell--number"),
                       Td(_money(s["net"]), cls="cell--number"),
                       Td(_money(s["super_guarantee"]), cls="cell--number"), Td(note), Td(pdf)))
    t = run["totals"]
    rows.append(Tr(Td("Total"), Td(_money(t["gross"]), cls="cell--number"),
                   Td(_money(t["payg"]), cls="cell--number"),
                   Td(_money(Decimal(t["deductions"]) + Decimal(t["salary_sacrifice_super"])
                             + Decimal(t["salary_sacrifice_other"])), cls="cell--number"),
                   Td(_money(t["net"]), cls="cell--number"),
                   Td(_money(t["super_guarantee"]), cls="cell--number"), Td(""), Td("")))
    return Table(head, Tbody(*rows), cls="data-table")


def _journal_table(entries: list[dict]) -> Table:
    head = Thead(Tr(Th("Account"), Th("Debit", cls="text-right"), Th("Credit", cls="text-right")))
    rows = [Tr(Td(e["account"]),
               Td(_money(e["debit"]) if Decimal(e["debit"]) else "", cls="cell--number"),
               Td(_money(e["credit"]) if Decimal(e["credit"]) else "", cls="cell--number"))
            for e in entries]
    return Table(head, Tbody(*rows), cls="data-table")


def _run_view(run: dict, journal: dict | None) -> Div:
    actions = [Button(label, type="button", cls="btn btn--primary" if primary else "btn btn--sm btn--ghost",
                      hx_post=f"/payroll/pay-runs/{run['id']}/{action}", hx_swap="none")
               for action, label, primary in RUN_ACTIONS.get(run["status"], [])]
    if run["status"] in ("finalised", "posted", "paid"):
        actions.append(A("Bank file (ABA)", href=f"/payroll/pay-runs/{run['id']}/aba",
                         cls="btn btn--sm btn--ghost"))
    notices = []
    if run["table_status"] and run["table_status"] != "verified":
        notices.append(flash(f"Calculated with the FY{run['table_year']} tax table, which is "
                             f"{run['table_status']}. This run can be reviewed but not finalised "
                             "until the table is verified.", kind="warning"))
    if run["errors"]:
        notices.append(flash(f"{run['errors']} payslip(s) could not be calculated. "
                             "See the notes column.", kind="error"))
    details = Div(
        Div(Span("Status", cls="detail-label"), Span(_badge(run["status"]), cls="detail-value")),
        Div(Span("Period", cls="detail-label"),
            Span(f"{run['period'].capitalize()}, {run['period_start']} to {run['period_end']}",
                 cls="detail-value")),
        Div(Span("Payment date", cls="detail-label"), Span(run["payment_date"], cls="detail-value")),
        Div(Span("Ledger journal", cls="detail-label"),
            Span(run["journal_id"] or "Not posted", cls="detail-value")),
        cls="detail-grid")
    parts = [breadcrumbs([("Payroll", None), ("Pay runs", "/payroll/pay-runs"), (run["payment_date"], None)]),
             page_header(f"Pay run {run['payment_date']}", *actions), *notices,
             Div(details, cls="detail-card"),
             Div(H3("Payslips", cls="section-title"), _slips_table(run), cls="section-card")]
    if run["status"] == "draft" and run["payslips"]:
        parts.append(_line_form(run["id"], run["payslips"]))
    if journal:
        parts.append(Div(H3("Ledger journal", cls="section-title"),
                         P(journal["memo"], cls="text-muted"), _journal_table(journal["entries"]),
                         cls="section-card"))
    return Div(*parts)


def _form_value(form, key: str):
    value = (form.get(key) or "").strip()
    return value or None


def _setup_pay_run_routes(app) -> None:

    def _error(status: int, payload: dict, fallback: str) -> HTMLResponse:
        if status == 401:
            return HTMLResponse("", status_code=401, headers={"HX-Redirect": "/login"})
        detail = payload.get("detail") if isinstance(payload.get("detail"), str) else ""
        return HTMLResponse("", status_code=status or 502,
                            headers=toast_header(detail or fallback, "error"))

    @app.get("/payroll/pay-runs")
    async def runs_page(request: Request):
        status, payload = await _call(request, "GET", RUNS_API)
        if status == 401:
            return RedirectResponse("/login", status_code=302)
        if status == 403:
            return RedirectResponse("/dashboard", status_code=302)
        settings, _ = await _context(request)
        body = _runs_view(payload.get("items", []), error=None if status == 200 else RUNS_ERROR)
        return await base_shell(body, title="Pay runs - Celerp", nav_active="payroll_runs",
                                request=request, company_settings=settings)

    @app.post("/payroll/pay-runs/create")
    async def runs_create(request: Request):
        form = await request.form()
        body = {k: _form_value(form, k) for k in ("period", "period_start", "period_end", "payment_date")}
        status, payload = await _call(request, "POST", RUNS_API, json=body)
        if status != 201:
            return _error(status, payload, "The pay run could not be created")
        return HTMLResponse("", headers={"HX-Redirect": f"/payroll/pay-runs/{payload['id']}"})

    @app.get("/payroll/pay-runs/{run_id}")
    async def run_page(request: Request, run_id: str):
        status, run = await _call(request, "GET", f"{RUNS_API}/{run_id}")
        if status == 401:
            return RedirectResponse("/login", status_code=302)
        if status in (403, 404):
            return RedirectResponse("/payroll/pay-runs", status_code=302)
        settings, _ = await _context(request)
        if status != 200:
            body = Div(flash("This pay run could not be loaded, so none of it is shown.", kind="error"),
                       empty_state_cta("Could not load the pay run", "Retry", f"/payroll/pay-runs/{run_id}"))
        else:
            jstatus, journal = await _call(request, "GET", f"{RUNS_API}/{run_id}/journal")
            body = _run_view(run, journal if jstatus == 200 and run["status"] != "draft" else None)
        return await base_shell(body, title="Pay run - Celerp", nav_active="payroll_runs",
                                request=request, company_settings=settings)

    @app.post("/payroll/pay-runs/{run_id}/lines")
    async def run_add_line(request: Request, run_id: str):
        form = await request.form()
        slip_id = _form_value(form, "slip_id")
        body = {"code": (form.get("category") or "gross").upper()[:30],
                **{k: v for k in ("category", "name", "hours", "rate", "amount")
                   if (v := _form_value(form, k)) is not None}}
        status, payload = await _call(request, "POST",
                                      f"{RUNS_API}/{run_id}/payslips/{slip_id}/lines", json=body)
        if status != 201:
            return _error(status, payload, "The line could not be added")
        return HTMLResponse("", headers={"HX-Redirect": f"/payroll/pay-runs/{run_id}"})

    @app.post("/payroll/pay-runs/{run_id}/{action}")
    async def run_action(request: Request, run_id: str, action: str):
        if action not in {"finalise", "discard", "post", "mark-paid"}:
            return HTMLResponse("", status_code=404)
        status, payload = await _call(request, "POST", f"{RUNS_API}/{run_id}/{action}")
        if status != 200:
            return _error(status, payload, f"The pay run could not be {action.replace('-', ' ')}ed")
        target = "/payroll/pay-runs" if action == "discard" else f"/payroll/pay-runs/{run_id}"
        return HTMLResponse("", headers={"HX-Redirect": target})

    async def _download(request: Request, path: str) -> Response:
        try:
            r = await api_request(request, "GET", path)
        except Exception as exc:  # noqa: BLE001
            log.warning("payroll: download %s failed: %s", path, exc)
            return Response("The file could not be made: Celerp could not be reached.",
                            status_code=502, media_type="text/plain")
        if r.status_code != 200:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = None
            return Response(detail if isinstance(detail, str) else "The file could not be made.",
                            status_code=r.status_code, media_type="text/plain")
        return Response(r.content, media_type=r.headers.get("content-type", "application/octet-stream"),
                        headers={"Content-Disposition": r.headers.get("content-disposition", "attachment")})

    @app.get("/payroll/pay-runs/{run_id}/aba")
    async def run_aba(request: Request, run_id: str):
        return await _download(request, f"{RUNS_API}/{run_id}/aba")

    @app.get("/payroll/pay-runs/{run_id}/payslips/{slip_id}/pdf")
    async def run_payslip_pdf(request: Request, run_id: str, slip_id: str):
        return await _download(request, f"{RUNS_API}/{run_id}/payslips/{slip_id}/pdf")
