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

from breezio_au_payroll import ledger
from breezio_au_payroll.models import LEAVE_TYPES, PAY_ITEM_CATEGORIES, PAY_ITEM_KINDS, SUPER_TYPES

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
    _setup_pay_item_routes(app)
    _setup_pay_run_routes(app)


# ── employee page (tabs) ──────────────────────────────────────────────────────

EMPLOYEE_FORM_ID = "payroll-employee-form"
CHOICES = {
    "employment_basis": list(BASIS.items()),
    "employment_category": [("permanent", "Permanent"), ("temporary", "Temporary (includes fixed-term)")],
    "gender": [("", "Not stated"), ("F", "Female"), ("M", "Male"), ("X", "Indeterminate/intersex/unspecified")],
    "payslip_delivery": [("email", "To be emailed"), ("print", "To be printed"), ("none", "Not delivered")],
    "residency": [("resident", "Australian resident"), ("foreign", "Foreign resident"),
                  ("whm", "Working holiday maker")],
    "medicare_variation": [("none", "No variation"), ("half", "Half exemption"),
                           ("full", "Full exemption")],
    "tfn_status": [("provided", "Employee has a tax file number"), ("applied", "Applied for"),
                   ("under18", "Under 18, earning under the threshold"),
                   ("pensioner", "Pensioner"), ("not_provided", "Not provided")],
    "income_type": [("SAW", "Salary and wages"), ("CHP", "Closely held payee"),
                    ("IAA", "Inbound assignee to Australia"), ("WHM", "Working holiday maker"),
                    ("SWP", "Seasonal worker programme"), ("FEI", "Foreign employment income"),
                    ("JPD", "Joint petroleum development area"), ("VOL", "Voluntary agreement"),
                    ("LAB", "Labour hire"), ("OSP", "Other specified payments")],
    "pay_frequency": [(p, p.capitalize()) for p in ("weekly", "fortnightly", "monthly", "quarterly")],
    "rate_unit": [("annual", "Salary"), ("hour", "Hourly")],
}
# tab: (label, [(section title, [(field, label, kind)])], item kinds shown on the tab)
# kind: text | date | number | select | check | secret
TABS = {
    "details": ("Employment details", [
        ("Personal", [("first_name", "First name", "text"), ("last_name", "Last name", "text"),
                      ("email", "Email", "text"), ("date_of_birth", "Date of birth", "date"),
                      ("gender", "Gender", "select")]),
        ("Employment", [("start_date", "Start date", "date"), ("end_date", "Termination date", "date"),
                        ("employment_category", "Employment category", "select"),
                        ("employment_basis", "Employment basis", "select"),
                        ("award_code", "Award code", "text"),
                        ("classification", "Employment classification", "text")]),
        ("Pay slips", [("payslip_delivery", "Default pay slip delivery", "select"),
                       ("payslip_email", "Pay slip email", "text")]),
    ], ()),
    "salary": ("Salary and wages", [
        ("Pay details", [("rate_unit", "Pay basis", "select"),
                         ("pay_rate", "Annual salary or hourly rate ($)", "number"),
                         ("pay_frequency", "Pay cycle", "select"),
                         ("ordinary_hours_per_week", "Ordinary hours per week", "number"),
                         ("wage_gl_account", "Wage expense account (blank: 6100)", "text")]),
    ], ("wage",)),
    "leave": ("Leave", [], ()),
    "deductions": ("Deductions", [], ("deduction",)),
    "super": ("Superannuation", [
        ("Super fund", [("super_fund_usi", "Fund USI", "text"), ("super_fund_abn", "Fund ABN", "text"),
                        ("super_member_number", "Member number", "text")]),
    ], ("super",)),
    "expenses": ("Expenses", [], ("expense",)),
    "taxes": ("Taxes", [
        ("Tax details", [("tfn_status", "Tax file number (TFN) status", "select"),
                         ("tfn", "Tax file number (leave blank to keep the one on file)", "secret")]),
        ("Tax table calculations", [
            ("residency", "Residency for tax", "select"),
            ("tax_free_threshold", "Claims the tax-free threshold", "check"),
            ("medicare_variation", "Medicare levy variation", "select"),
            ("study_loan", "Has a study or training support loan", "check"),
            ("income_type", "Income type", "select"), ("country_code", "Country code (STP)", "text"),
            ("withholding_variation_rate", "Withholding variation rate % (blank: none)", "number"),
            ("tax_offsets_annual", "Total rebates (tax offsets) per year ($)", "number"),
            ("extra_tax_per_pay", "Extra tax per pay ($)", "number")]),
    ], ("tax",)),
    "bank": ("Payment details", [
        ("Bank account", [("bank_bsb", "BSB", "text"),
                          ("bank_account", "Account number (leave blank to keep the one on file)", "secret"),
                          ("bank_account_name", "Account name", "text")]),
    ], ()),
    "standard": ("Standard pay", [], ()),
    "history": ("Pay history", [], ()),
}
NUMBER_FIELDS = {"pay_rate", "ordinary_hours_per_week", "withholding_variation_rate",
                 "tax_offsets_annual", "extra_tax_per_pay"}
EMPLOYEE_ERROR = "This employee could not be loaded, so none of their details are shown."
ITEM_KIND_LABEL = {"wage": "wage", "deduction": "deduction", "super": "superannuation",
                   "expense": "expense", "tax": "tax"}


def _tab_of(request: Request) -> str:
    tab = request.query_params.get("tab") or "details"
    return tab if tab in TABS else "details"


def _tab_bar(employee_id: str, active: str) -> Div:
    return Div(*[A(label, href=f"/payroll/employees/{employee_id}?tab={key}",
                   cls=f"tab-link {'tab-link--active' if key == active else ''}")
                 for key, (label, _s, _k) in TABS.items()], cls="tab-bar")


def _field(employee: dict, field: str, label: str, kind: str, *, can_edit: bool) -> Div:
    value = employee.get(field)
    disabled = {} if can_edit else {"disabled": True}
    if kind == "select":
        control = Select(*[Option(text, value=key, selected=key == (value or ""))
                           for key, text in CHOICES[field]],
                         name=field, cls="form-input", aria_label=label, **disabled)
    elif kind == "check":
        # The hidden marker says the box was on the form, so an unticked box saves as "no".
        return Div(Input(type="hidden", name=f"{field}__shown", value="1"),
                   Label(Input(type="checkbox", name=field, value="on", checked=bool(value), **disabled),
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


def _derived(employee: dict, tab: str) -> list:
    """Read-only figures worked out from the fields, shown beside them."""
    if tab == "details" and employee.get("age") is not None:
        return [P(f"Calculated age: {employee['age']}", cls="form-hint")]
    if tab == "salary":
        return [P(f"Hourly rate: ${employee.get('hourly_rate', 0):,.4f}. "
                  f"Hours in a pay cycle: {employee.get('hours_per_pay', 0):g}.", cls="form-hint")]
    return []


def _employee_form(employee: dict, tab: str, *, can_edit: bool) -> Form | str:
    _label, sections, _kinds = TABS[tab]
    if not sections:
        return ""
    blocks = [Div(H3(title, cls="section-title"),
                  *[_field(employee, f, label, kind, can_edit=can_edit) for f, label, kind in fields],
                  cls="section-card")
              for title, fields in sections]
    actions = (Div(Button("Save", type="submit", cls="btn btn--primary"), cls="form-actions")
               if can_edit else "")
    return Form(*blocks, *_derived(employee, tab), actions, id=EMPLOYEE_FORM_ID, cls="form-card",
                hx_post=f"/payroll/employees/{employee['id']}/save?tab={tab}",
                hx_target=f"#{EMPLOYEE_FORM_ID}", hx_swap="outerHTML")


def _allocated_table(employee_id: str, tab: str, allocations: list[dict], kinds: tuple, *,
                     can_edit: bool) -> Table:
    head = Thead(Tr(Th("Name"), Th("Type"), Th("Standard hours", cls="text-right"),
                    Th("Standard amount ($)", cls="text-right"), Th("Standard %", cls="text-right"),
                    Th("", cls="cell--actions")))
    rows = []
    for a in allocations:
        item = a["pay_item"]
        if item["kind"] not in kinds:
            continue
        automatic = item["code"] in ("BASE_SALARY", "BASE_HOURLY", "PAYG", "SG")
        kind_text = (item["wage_basis"].capitalize() if item["kind"] == "wage"
                     else ITEM_KIND_LABEL.get(item["kind"], item["kind"]).capitalize())
        if automatic or not can_edit:
            cells = [Td(f"{a['standard_hours']:g}" if a["standard_hours"] else EMPTY, cls="cell--number"),
                     Td(_money(a["standard_amount"]) if a["standard_amount"] else EMPTY, cls="cell--number"),
                     Td(f"{a['standard_percent']:g}" if a["standard_percent"] else EMPTY, cls="cell--number"),
                     Td("Automatic" if automatic else "")]
        else:
            form_id = f"alloc-{a['id']}"
            def num(name, value, label):
                return Input(type="number", name=name, value=f"{value:g}" if value else "", step="0.0001",
                             min="0", cls="form-input form-input--narrow", form=form_id, aria_label=label)
            cells = [Td(num("standard_hours", a["standard_hours"], f"{item['name']} standard hours")),
                     Td(num("standard_amount", a["standard_amount"], f"{item['name']} standard amount")),
                     Td(num("standard_percent", a["standard_percent"], f"{item['name']} standard percent")),
                     Td(Form(Button("Save", type="submit", cls="btn btn--sm btn--ghost"), id=form_id,
                             hx_post=f"/payroll/employees/{employee_id}/items/{a['id']}?tab={tab}",
                             hx_swap="none"),
                        Button("Remove", type="button", cls="btn btn--sm btn--ghost",
                               hx_post=f"/payroll/employees/{employee_id}/items/{a['id']}/remove?tab={tab}",
                               hx_swap="none"))]
        rows.append(Tr(Td(item["name"]), Td(kind_text), *cells))
    if not rows:
        rows = [Tr(Td("None allocated yet.", colspan="6", cls="text-muted"))]
    return Table(head, Tbody(*rows), cls="data-table")


def _allocate_form(employee_id: str, tab: str, items: list[dict], allocations: list[dict],
                   kinds: tuple) -> Form | str:
    taken = {a["pay_item"]["id"] for a in allocations}
    choices = [i for i in items if i["kind"] in kinds and i["id"] not in taken and not i["archived"]]
    if not choices:
        return P("Every pay item of this type is already allocated. Create more on ",
                 A("Pay items", href="/payroll/pay-items"), ".", cls="form-hint")
    return Form(
        Div(Label("Add pay item", cls="form-label"),
            Select(*[Option(i["name"], value=i["id"]) for i in choices], name="pay_item_id",
                   cls="form-input", aria_label="Pay item to allocate"), cls="form-group"),
        Div(Label("Standard hours", cls="form-label"),
            Input(type="number", name="standard_hours", step="0.0001", min="0", cls="form-input"),
            cls="form-group"),
        Div(Label("Standard amount ($)", cls="form-label"),
            Input(type="number", name="standard_amount", step="0.01", min="0", cls="form-input"),
            cls="form-group"),
        Div(Label("Standard %", cls="form-label"),
            Input(type="number", name="standard_percent", step="0.0001", min="0", max="100",
                  cls="form-input"), cls="form-group"),
        Div(Button("Allocate", type="submit", cls="btn btn--primary"), cls="form-actions"),
        hx_post=f"/payroll/employees/{employee_id}/items?tab={tab}", hx_swap="none", cls="form-card")


def _leave_block(employee_id: str, leave: dict, *, can_edit: bool) -> Div:
    head = Thead(Tr(Th("Leave"), Th("Carry over (h)", cls="text-right"),
                    Th("Year to date (h)", cls="text-right"), Th("Total (h)", cls="text-right")))
    rows = [Tr(Td(b["name"]), Td(f"{float(b['carry_over']):,.3f}", cls="cell--number"),
               Td(f"{float(b['year_to_date']):,.3f}", cls="cell--number"),
               Td(f"{float(b['total']):,.2f}", cls="cell--number")) for b in leave["balances"]]
    parts = [Div(H3("Leave balances", cls="section-title"),
                 P(f"As at {leave['as_of']}. Accrued in finalised pay runs, less leave taken, plus "
                   "carry-over and adjustments.", cls="form-hint"),
                 Table(head, Tbody(*rows), cls="data-table"), cls="section-card")]
    if can_edit:
        parts.append(Form(
            H3("Balance adjustment", cls="section-title"),
            Div(Label("Leave", cls="form-label"),
                Select(Option("Annual leave", value="annual"), Option("Personal/carer's leave", value="personal"),
                       name="leave_type", cls="form-input", aria_label="Leave"), cls="form-group"),
            Div(Label("Type", cls="form-label"),
                Select(Option("Carry over (opening balance)", value="carry_over"),
                       Option("Adjustment", value="adjustment"),
                       name="kind", cls="form-input", aria_label="Adjustment type"), cls="form-group"),
            Div(Label("Hours (negative to take away)", cls="form-label"),
                Input(type="number", name="hours", step="0.001", required=True, cls="form-input"),
                cls="form-group"),
            Div(Label("Effective date", cls="form-label"),
                Input(type="date", name="effective_date", required=True, cls="form-input"), cls="form-group"),
            Div(Label("Note", cls="form-label"),
                Input(type="text", name="note", maxlength="200", cls="form-input"), cls="form-group"),
            Div(Button("Adjust balance", type="submit", cls="btn btn--primary"), cls="form-actions"),
            hx_post=f"/payroll/employees/{employee_id}/leave", hx_swap="none", cls="form-card"))
    if leave["adjustments"]:
        parts.append(Div(H3("Adjustments", cls="section-title"), Table(
            Thead(Tr(Th("Date"), Th("Leave"), Th("Type"), Th("Hours", cls="text-right"), Th("Note"))),
            Tbody(*[Tr(Td(a["effective_date"]), Td(a["leave_type"].capitalize()),
                       Td("Carry over" if a["kind"] == "carry_over" else "Adjustment"),
                       Td(a["hours"], cls="cell--number"), Td(a["note"] or EMPTY))
                    for a in leave["adjustments"]]), cls="data-table"), cls="section-card"))
    return Div(*parts)


def _standard_block(standard: dict) -> Div:
    head = Thead(Tr(Th("Pay item"), Th("Hours", cls="text-right"), Th("Rate", cls="text-right"),
                    Th("Amount ($)", cls="text-right")))
    rows = [Tr(Td(l["name"]), Td(l["hours"] if float(l["hours"]) else EMPTY, cls="cell--number"),
               Td(l["rate"] if float(l["rate"]) else EMPTY, cls="cell--number"),
               Td(_money(l["amount"]), cls="cell--number")) for l in standard["lines"]]
    parts = [H3("Standard pay", cls="section-title"),
             P("What every new pay run starts with for this employee: base pay from the pay basis, "
               "plus each allocated item with a standard amount, hours or percentage.", cls="form-hint"),
             Table(head, Tbody(*rows), cls="data-table")]
    r = standard.get("result")
    if r:
        parts.append(Table(Tbody(*[Tr(Td(label), Td(_money(r[key]), cls="cell--number")) for label, key in (
            ("Gross pay", "gross"), ("PAYG withholding", "payg"), ("Deductions", "deductions"),
            ("Net pay", "net"), ("Super guarantee", "super_guarantee"))]), cls="data-table"))
        if r.get("warnings"):
            parts += [P(w, cls="form-hint") for w in r["warnings"]]
    elif standard.get("error"):
        parts.append(flash(standard["error"], kind="error"))
    return Div(*parts, cls="section-card")


def _history_block(employee_id: str, history: dict, *, can_edit: bool) -> Div:
    month = history["month"][:7]
    picker = Form(Div(Label("Pay history for", cls="form-label"),
                      Input(type="month", name="month", value=month, cls="form-input",
                            aria_label="Month"), cls="form-group"),
                  Input(type="hidden", name="tab", value="history"),
                  Div(Button("Show", type="submit", cls="btn btn--sm btn--ghost"), cls="form-actions"),
                  method="get", action=f"/payroll/employees/{employee_id}", cls="form-card")
    rows = []
    for i, entry in enumerate(history["entries"]):
        item = entry["pay_item"]
        disabled = {} if can_edit else {"disabled": True}
        rows.append(Tr(Td(item["name"]), Td(ITEM_KIND_LABEL.get(item["kind"], item["kind"]).capitalize()),
                       Td(Input(type="hidden", name=f"pay_item_id_{i}", value=item["id"]),
                          Input(type="number", name=f"hours_{i}", value=entry["hours"], step="0.0001",
                                min="0", cls="form-input form-input--narrow",
                                aria_label=f"{item['name']} hours", **disabled)),
                       Td(Input(type="number", name=f"amount_{i}", value=entry["amount"], step="0.01",
                                cls="form-input form-input--narrow",
                                aria_label=f"{item['name']} amount", **disabled))))
    ytd = history["year_to_date"]
    table = Table(Thead(Tr(Th("Pay item"), Th("Type"), Th("Activity (hrs)"), Th("Activity ($)"))),
                  Tbody(*rows), cls="data-table")
    form = Form(Input(type="hidden", name="month", value=history["month"]), table,
                (Div(Button("Save month", type="submit", cls="btn btn--primary"), cls="form-actions")
                 if can_edit else ""),
                hx_post=f"/payroll/employees/{employee_id}/history", hx_swap="none", cls="form-card")
    return Div(picker,
               P("Opening balances: pay before this employee was paid in Celerp this financial year. "
                 "They count toward year-to-date totals and the super maximum contribution base.",
                 cls="form-hint"),
               form,
               Div(H3("Year to date", cls="section-title"), Table(Tbody(
                   Tr(Td("Gross pay"), Td(_money(ytd["gross"]), cls="cell--number")),
                   Tr(Td("PAYG withheld"), Td(_money(ytd["payg"]), cls="cell--number")),
                   Tr(Td("Super guarantee"), Td(_money(ytd["super_guarantee"]), cls="cell--number"))),
                   cls="data-table"), cls="section-card"))


def _employee_view(employee: dict, tab: str, *, can_edit: bool, extra: dict) -> Div:
    actions = []
    if can_edit:
        verb = "restore" if employee["archived"] else "archive"
        actions.append(Button(verb.capitalize(), type="button", cls="btn btn--sm btn--ghost",
                              hx_post=f"/payroll/employees/{employee['id']}/{verb}", hx_swap="none"))
    notices = [flash("This employee is archived and is left out of new pay runs.", kind="info")
               ] if employee["archived"] else []
    _label, _sections, kinds = TABS[tab]
    body = [_employee_form(employee, tab, can_edit=can_edit)]
    if "error" in extra:
        body.append(flash(extra["error"], kind="error"))
    elif kinds:
        body.append(Div(H3(f"Allocated {TABS[tab][0].lower()} pay items", cls="section-title"),
                        _allocated_table(employee["id"], tab, extra["allocations"], kinds,
                                         can_edit=can_edit), cls="section-card"))
        if can_edit and kinds != ("tax",):
            body.append(_allocate_form(employee["id"], tab, extra["items"], extra["allocations"], kinds))
    elif tab == "leave":
        body.append(_leave_block(employee["id"], extra["leave"], can_edit=can_edit))
    elif tab == "standard":
        body.append(_standard_block(extra["standard"]))
    elif tab == "history":
        body.append(_history_block(employee["id"], extra["history"], can_edit=can_edit))
    return Div(breadcrumbs([("Payroll", None), ("Employees", "/payroll"), (employee["name"], None)]),
               page_header(employee["name"], *actions), *notices, _tab_bar(employee["id"], tab), *body)


def _employee_body(form, tab: str) -> dict:
    """The PATCH body from one tab's form. A field that was not on the form is left
    alone. Blank secrets are left out, so the stored TFN and account number stay;
    blank dates and numbers are cleared."""
    body: dict = {}
    for _title, fields in TABS[tab][1]:
        for field, _label, kind in fields:
            if kind == "check":
                if f"{field}__shown" in form:
                    body[field] = (form.get(field) or "") == "on"
                continue
            if field not in form:
                continue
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
    if "country_code" in body:
        body["country_code"] = body["country_code"].upper() or "AU"
    if body.get("tfn"):
        body.pop("tfn_status", None)   # entering a TFN marks it provided
    for field in ("pay_rate", "ordinary_hours_per_week", "tax_offsets_annual", "extra_tax_per_pay"):
        if field in body and body[field] is None:
            body.pop(field)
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


def _number(form, key: str) -> str | None:
    value = (form.get(key) or "").strip()
    return value or None


def _setup_employee_routes(app) -> None:

    def _back(employee_id: str, tab: str, extra: str = "") -> HTMLResponse:
        return HTMLResponse("", headers={"HX-Redirect": f"/payroll/employees/{employee_id}?tab={tab}{extra}"})

    def _refused(status: int, payload: dict, fallback: str) -> HTMLResponse:
        if status == 401:
            return HTMLResponse("", status_code=401, headers={"HX-Redirect": "/login"})
        return HTMLResponse("", status_code=status or 502,
                            headers=toast_header(_api_message(payload, fallback), "error"))

    async def _extra(request: Request, employee_id: str, tab: str) -> dict:
        """What the tab shows besides the employee's own fields."""
        base = f"{API}/{employee_id}"
        if TABS[tab][2]:
            s1, allocations = await _call(request, "GET", f"{base}/pay-items")
            s2, items = await _call(request, "GET", "/api/payroll/pay-items")
            if s1 != 200 or s2 != 200:
                return {"error": "The pay items could not be loaded, so none are shown."}
            return {"allocations": allocations.get("items", []), "items": items.get("items", [])}
        if tab == "leave":
            status, payload = await _call(request, "GET", f"{base}/leave")
            return {"leave": payload} if status == 200 else {"error": "Leave balances could not be loaded."}
        if tab == "standard":
            status, payload = await _call(request, "GET", f"{base}/standard-pay")
            return {"standard": payload} if status == 200 else {"error": "Standard pay could not be worked out."}
        if tab == "history":
            month = request.query_params.get("month")
            params = {"month": f"{month}-01"} if month and len(month) == 7 else None
            status, payload = await _call(request, "GET", f"{base}/pay-history", params=params)
            return {"history": payload} if status == 200 else {"error": "Pay history could not be loaded."}
        return {}

    @app.get("/payroll/employees/{employee_id}")
    async def employee_page(request: Request, employee_id: str):
        status, employee = await _call(request, "GET", f"{API}/{employee_id}")
        if status == 401:
            return RedirectResponse("/login", status_code=302)
        if status in (403, 404):
            return RedirectResponse("/payroll", status_code=302)
        settings, can_edit = await _context(request)
        tab = _tab_of(request)
        if status == 200:
            body = _employee_view(employee, tab, can_edit=can_edit,
                                  extra=await _extra(request, employee_id, tab))
        else:
            body = Div(flash(EMPLOYEE_ERROR, kind="error"),
                       empty_state_cta("Could not load the employee", "Retry",
                                       f"/payroll/employees/{employee_id}"))
        return await base_shell(body, title="Employee - Celerp", nav_active="payroll_employees",
                                request=request, company_settings=settings)

    @app.post("/payroll/employees/{employee_id}/save")
    async def employee_save(request: Request, employee_id: str):
        tab = _tab_of(request)
        body = _employee_body(await request.form(), tab)
        status, payload = await _call(request, "PATCH", f"{API}/{employee_id}", json=body)
        if status != 200:
            # Not swapped: the form stays as the user typed it, and the toast says why.
            return _refused(status, payload, "The employee could not be saved")
        _settings, can_edit = await _context(request)
        return HTMLResponse(to_xml(_employee_form(payload, tab, can_edit=can_edit)),
                            headers=toast_header(f"Saved {payload['name']}", "success"))

    @app.post("/payroll/employees/{employee_id}/items")
    async def employee_allocate(request: Request, employee_id: str):
        form = await request.form()
        body = {"pay_item_id": form.get("pay_item_id") or "",
                **{k: v for k in ("standard_hours", "standard_amount", "standard_percent")
                   if (v := _number(form, k)) is not None}}
        status, payload = await _call(request, "POST", f"{API}/{employee_id}/pay-items", json=body)
        if status != 201:
            return _refused(status, payload, "The pay item could not be allocated")
        return _back(employee_id, _tab_of(request))

    @app.post("/payroll/employees/{employee_id}/items/{allocation_id}")
    async def employee_allocation_save(request: Request, employee_id: str, allocation_id: str):
        form = await request.form()
        body = {k: _number(form, k) or "0" for k in ("standard_hours", "standard_amount", "standard_percent")}
        status, payload = await _call(request, "PATCH",
                                      f"{API}/{employee_id}/pay-items/{allocation_id}", json=body)
        if status != 200:
            return _refused(status, payload, "The standard pay could not be saved")
        return _back(employee_id, _tab_of(request))

    @app.post("/payroll/employees/{employee_id}/items/{allocation_id}/remove")
    async def employee_allocation_remove(request: Request, employee_id: str, allocation_id: str):
        status, payload = await _call(request, "DELETE",
                                      f"{API}/{employee_id}/pay-items/{allocation_id}")
        if status != 200:
            return _refused(status, payload, "The pay item could not be removed")
        return _back(employee_id, _tab_of(request))

    @app.post("/payroll/employees/{employee_id}/leave")
    async def employee_leave(request: Request, employee_id: str):
        form = await request.form()
        body = {"leave_type": form.get("leave_type") or "", "kind": form.get("kind") or "adjustment",
                "hours": _number(form, "hours") or "0", "effective_date": form.get("effective_date") or "",
                "note": (form.get("note") or "").strip()}
        status, payload = await _call(request, "POST", f"{API}/{employee_id}/leave-adjustments", json=body)
        if status != 201:
            return _refused(status, payload, "The leave balance could not be adjusted")
        return _back(employee_id, "leave")

    @app.post("/payroll/employees/{employee_id}/history")
    async def employee_history(request: Request, employee_id: str):
        form = await request.form()
        entries, i = [], 0
        while f"pay_item_id_{i}" in form:
            entries.append({"pay_item_id": form.get(f"pay_item_id_{i}"),
                            "hours": _number(form, f"hours_{i}") or "0",
                            "amount": _number(form, f"amount_{i}") or "0"})
            i += 1
        month = form.get("month") or ""
        status, payload = await _call(request, "PUT", f"{API}/{employee_id}/pay-history",
                                      json={"month": month, "entries": entries})
        if status != 200:
            return _refused(status, payload, "The pay history could not be saved")
        return _back(employee_id, "history", f"&month={month[:7]}")

    @app.post("/payroll/employees/{employee_id}/{verb}")
    async def employee_archive(request: Request, employee_id: str, verb: str):
        if verb not in ("archive", "restore"):
            return HTMLResponse("", status_code=404)
        status, payload = await _call(request, "POST", f"{API}/{employee_id}/{verb}")
        if status != 200:
            return _refused(status, payload, f"The employee could not be {verb}d")
        return HTMLResponse("", headers={"HX-Redirect": f"/payroll/employees/{employee_id}"})


# ── pay item settings ─────────────────────────────────────────────────────────

ITEMS_API = "/api/payroll/pay-items"
ITEM_FORM_ID = "payroll-item-form"
ITEMS_ERROR = ("Pay items could not be loaded, so none are shown below. "
               "That is a connection problem, not an empty list.")
KIND_FILTERS = [("wage", "Wages and salary"), ("super", "Superannuation"), ("deduction", "Deductions"),
                ("expense", "Expenses"), ("tax", "Tax")]
CREATE_LABEL = {"wage": "wage", "super": "super", "deduction": "deduction", "expense": "expense"}
ITEM_CHOICES = {
    "kind": [(k, v) for k, v in PAY_ITEM_KINDS.items()],
    "category": [(k, v) for k, v in PAY_ITEM_CATEGORIES.items()],
    "wage_basis": [("hourly", "Hourly (hours x the employee's rate)"), ("salary", "Salary (an amount)")],
    "leave_type": [("", "Not leave")] + [(k, v) for k, v in LEAVE_TYPES.items()],
    "super_type": [("", "Not super")] + [(k, v) for k, v in SUPER_TYPES.items() if k != "sg"],
    "calc_method": [("fixed", "Fixed amount"), ("percent", "Percentage")],
}
# (field, label, kind, hint) - kind: text | number | select | check
ITEM_FIELDS = [
    ("code", "Code", "text", "A short unique code, such as UNION or WCOMP. It cannot change later."),
    ("name", "Pay item name", "text", "How the item is listed in Celerp."),
    ("payslip_name", "Name for pay slip", "text", "Printed on payslips. Blank: the pay item name."),
    ("kind", "Type", "select", "Wage pays the employee; deduction comes out of net pay; super is "
                               "salary sacrifice or employer additional; expense is the employer's cost."),
    ("category", "ATO reporting category", "select", "How the amount is reported to the ATO in STP. "
                                                       "Set every \"To be assigned\" item before lodging."),
    ("stp_subtype", "STP sub-type", "text", "Allowance type, leave type or lump sum letter, when STP asks for one."),
    ("wage_basis", "Pay basis (wages)", "select", ""),
    ("rate_multiplier", "Rate multiplier (hourly wages)", "number", "1.5 for time and a half."),
    ("leave_type", "Leave", "select", "Paid leave lines come off the leave balance; leave without pay "
                                      "reduces a salary."),
    ("super_type", "Super type", "select", ""),
    ("calc_method", "Calculated as", "select", "A percentage of gross pay (super: of ordinary time earnings)."),
    ("default_amount", "Default amount ($)", "number", ""),
    ("default_percent", "Default percentage (%)", "number", ""),
    ("taxable", "Taxable (counts toward PAYG)", "check", ""),
    ("is_ote", "Ordinary time earnings (attracts super)", "check", ""),
    ("gl_account", "Expense account", "text", "Wages: the account debited (blank: the employee's or 6100). "
                                              "Expenses: the expense account (blank: 6120)."),
    ("liability_account", "Liability account", "text", "Deductions and expenses: the account credited "
                                                       "(blank: 2190 or 2195)."),
]
SYSTEM_EDITABLE = {"name", "payslip_name", "gl_account", "liability_account", "stp_subtype"}


def _basis(item: dict) -> str:
    """The third column: pay basis, contribution type or calculation basis."""
    if item["kind"] == "wage":
        basis = "Salary" if item["wage_basis"] == "salary" else "Hourly"
        multiplier = item["rate_multiplier"]
        return f"{basis} (x{multiplier:g})" if basis == "Hourly" and multiplier != 1 else basis
    if item["kind"] == "super":
        return SUPER_TYPES.get(item["super_type"], item["super_type"] or EMPTY)
    if item["calc_method"] == "percent":
        return f"Percent ({item['default_percent']:g}%)" if item["default_percent"] else "Percent"
    return f"Fixed Dollar ({_money(item['default_amount'])})" if item["default_amount"] else "User-Entered"


BASIS_HEADING = {"wage": "Pay basis", "super": "Contribution type", "deduction": "Calculation basis",
                 "expense": "Calculation basis"}


def _items_table(items: list[dict], kind: str) -> Table:
    heads = [sortable_th("Pay item name", 0), Th("Name for pay slip"), sortable_th(BASIS_HEADING[kind], 2)]
    if kind != "expense":
        heads.append(sortable_th("ATO reporting category", 3))
    rows = []
    for i in items:
        cells = [Td(A(i["name"], href=f"/payroll/pay-items/{i['id']}")),
                 Td(Span(i["payslip_name"] or i["name"], cls="text-muted")), Td(_basis(i))]
        if kind != "expense":
            cells.append(Td(PAY_ITEM_CATEGORIES.get(i["category"], i["category"])))
        rows.append(Tr(*cells))
    return Table(Thead(Tr(*heads)), Tbody(*rows), cls="data-table js-table", id="payroll-items-table",
                 **{"data-page-size": "50"})


def _tax_block(items: list[dict], tables: list[dict] | None, *, can_edit: bool) -> Div:
    payg = next((i for i in items if i["code"] == "PAYG"), None)
    parts = []
    if payg:
        disabled = {} if can_edit else {"disabled": True}
        parts.append(Form(
            H3("PAYG withholding", cls="section-title"),
            Div(Label("Linked payables account", cls="form-label"),
                Input(type="text", name="liability_account", value=payg["liability_account"],
                      cls="form-input", aria_label="Linked payables account", **disabled),
                P("The liability account PAYG withheld is credited to. Blank: 2130 (or the account set "
                  "in payroll settings).", cls="form-hint"), cls="form-group"),
            Div(Span("ATO reporting category", cls="detail-label"), Span("PAYG withholding", cls="detail-value"),
                cls="form-group"),
            (Div(Button("Save", type="submit", cls="btn btn--primary"), cls="form-actions") if can_edit else ""),
            id=ITEM_FORM_ID, cls="form-card", hx_post=f"/payroll/pay-items/{payg['id']}/save",
            hx_swap="none"))
    if tables is None:
        parts.append(flash("The tax tables could not be loaded.", kind="error"))
    else:
        verified = [t for t in tables if t["status"] == "verified"]
        latest = max(verified, key=lambda t: t["effective_from"]) if verified else None
        rows = [Tr(Td(f"FY{t['financial_year']}"), Td(t["effective_from"]), Td(t["effective_to"]),
                   Td(t["status"].capitalize()),
                   Td(f"{float(t['sg_rate']) * 100:g}%" if t["sg_rate"] else EMPTY, cls="cell--number"))
                for t in tables]
        parts.append(Div(
            H3("Tax table information", cls="section-title"),
            P(f"Tax table revision date: {latest['effective_from']}" if latest else
              "No tax table is verified yet.", cls="form-hint"),
            Table(Thead(Tr(Th("Table"), Th("From"), Th("To"), Th("Status"), Th("Super guarantee", cls="text-right"))),
                  Tbody(*rows), cls="data-table"), cls="section-card"))
    return Div(*parts)


def _item_field(item: dict, field: str, label: str, kind: str, hint: str, *, editable: bool) -> Div:
    value = item.get(field)
    disabled = {} if editable else {"disabled": True}
    if kind == "select":
        control = Select(*[Option(text, value=key, selected=key == (value or ""))
                           for key, text in ITEM_CHOICES[field]],
                         name=field, cls="form-input", aria_label=label, **disabled)
    elif kind == "check":
        return Div(Input(type="hidden", name=f"{field}__shown", value="1"),
                   Label(Input(type="checkbox", name=field, value="on", checked=bool(value), **disabled),
                         " ", label, cls="form-label--inline"),
                   P(hint, cls="form-hint") if hint else "", cls="form-group form-group--inline")
    else:
        attrs = {"step": "0.0001", "min": "0"} if kind == "number" else {}
        shown = "" if value is None else (f"{value:g}" if isinstance(value, float) else str(value))
        control = Input(type=kind, name=field, value=shown, cls="form-input", aria_label=label,
                        **attrs, **disabled)
    return Div(Label(label, cls="form-label"), control, P(hint, cls="form-hint") if hint else "",
               cls="form-group")


def _item_form(item: dict | None, *, can_edit: bool, kind: str = "wage") -> Form:
    """The create form (item None, for one type) or the edit form for one pay item."""
    item = item or {"kind": kind, "category": "unassigned" if kind != "deduction" else "deduction",
                    "wage_basis": "hourly", "rate_multiplier": 1.0, "calc_method": "fixed",
                    "taxable": kind == "wage", "is_ote": kind == "wage", "system": False}
    creating = "id" not in item
    fields = []
    for field, label, kind, hint in ITEM_FIELDS:
        if field == "code" and not creating:
            continue
        editable = can_edit and (not item.get("system") or field in SYSTEM_EDITABLE)
        fields.append(_item_field(item, field, label, kind, hint, editable=editable))
    notice = (P("Calculated automatically for every employee: only the name, accounts and STP "
                "sub-type can change.", cls="form-hint") if item.get("system") else "")
    actions = (Div(Button("Create pay item" if creating else "Save", type="submit", cls="btn btn--primary"),
                   cls="form-actions") if can_edit else "")
    url = "/payroll/pay-items/create" if creating else f"/payroll/pay-items/{item['id']}/save"
    title = f"Create {CREATE_LABEL.get(item['kind'], '')} pay item" if creating else "Settings"
    return Form(H3(title, cls="section-title"), notice, *fields, actions,
                id=ITEM_FORM_ID, cls="form-card", hx_post=url,
                **({"hx_swap": "none"} if creating else
                   {"hx_target": f"#{ITEM_FORM_ID}", "hx_swap": "outerHTML"}))


def _items_view(items: list[dict], kind: str, archived: bool, *, can_edit: bool,
                error: str | None = None, tables: list[dict] | None = None) -> Div:
    def link(key, label):
        query = "&".join(p for p in (f"kind={key}", "show=archived" if archived else "") if p)
        return A(label, href=f"/payroll/pay-items?{query}",
                 cls=f"tab-link {'tab-link--active' if key == kind else ''}")
    shown = sorted((i for i in items if i["kind"] == kind), key=lambda i: i["name"].lower())
    actions = [A("Active pay items" if archived else "Archived", cls="btn btn--sm btn--ghost",
                 href="/payroll/pay-items" if archived else "/payroll/pay-items?show=archived")]
    if error:
        block = Div(flash(error, kind="error"),
                    empty_state_cta("Could not load pay items", "Retry", "/payroll/pay-items"))
    elif kind == "tax" and not archived:
        block = _tax_block(items, tables, can_edit=can_edit)
    elif not shown:
        block = empty_state_cta("No archived pay items." if archived else "No pay items of this type yet.")
    else:
        block = Div(_items_table(shown, kind), table_pager("payroll-items-table"))
    creatable = can_edit and not archived and not error and kind in CREATE_LABEL
    return Div(breadcrumbs([("Payroll", None), ("Pay items", None)]),
               page_header("Archived pay items" if archived else "Pay items", *actions),
               Div(*[link(k, label) for k, label in KIND_FILTERS], cls="tab-bar"), block,
               (_item_form(None, can_edit=True, kind=kind) if creatable else ""),
               Script(ENHANCED_TABLE_JS))


def _item_body(form, *, creating: bool, system: bool) -> dict:
    """The API body from the pay item form. Fields not on the form are left alone."""
    body: dict = {}
    for field, _label, kind, _hint in ITEM_FIELDS:
        if field == "code" and not creating:
            continue
        if system and field not in SYSTEM_EDITABLE:
            continue
        if kind == "check":
            if f"{field}__shown" in form:
                body[field] = (form.get(field) or "") == "on"
            continue
        if field not in form:
            continue
        raw = (form.get(field) or "").strip()
        if kind == "number":
            body[field] = raw or "0"
        else:
            body[field] = raw
    if creating and body.get("code"):
        body["code"] = body["code"].upper().replace(" ", "_")
    return body


def _setup_pay_item_routes(app) -> None:

    def _refused(status: int, payload: dict, fallback: str) -> HTMLResponse:
        if status == 401:
            return HTMLResponse("", status_code=401, headers={"HX-Redirect": "/login"})
        return HTMLResponse("", status_code=status or 502,
                            headers=toast_header(_api_message(payload, fallback), "error"))

    @app.get("/payroll/pay-items")
    async def pay_items_page(request: Request):
        archived = request.query_params.get("show") == "archived"
        kind = request.query_params.get("kind") or "wage"
        kind = kind if kind in dict(KIND_FILTERS) else "wage"
        status, payload = await _call(request, "GET", ITEMS_API,
                                      params={"show": "archived"} if archived else None)
        if status == 401:
            return RedirectResponse("/login", status_code=302)
        if status == 403:
            return RedirectResponse("/dashboard", status_code=302)
        settings, can_edit = await _context(request)
        tables = None
        if kind == "tax":
            tstatus, tpayload = await _call(request, "GET", "/api/payroll/tax-tables")
            tables = tpayload.get("items", []) if tstatus == 200 else None
        body = _items_view(payload.get("items", []), kind, archived, can_edit=can_edit,
                           error=None if status == 200 else ITEMS_ERROR, tables=tables)
        return await base_shell(body, title="Pay items - Celerp", nav_active="payroll_items",
                                request=request, company_settings=settings)

    @app.post("/payroll/pay-items/create")
    async def pay_item_create(request: Request):
        body = _item_body(await request.form(), creating=True, system=False)
        status, payload = await _call(request, "POST", ITEMS_API, json=body)
        if status != 201:
            return _refused(status, payload, "The pay item could not be created")
        return HTMLResponse("", headers={"HX-Redirect": f"/payroll/pay-items/{payload['id']}"})

    @app.get("/payroll/pay-items/{item_id}")
    async def pay_item_page(request: Request, item_id: str):
        status, item = await _call(request, "GET", f"{ITEMS_API}/{item_id}")
        if status == 401:
            return RedirectResponse("/login", status_code=302)
        if status in (403, 404):
            return RedirectResponse("/payroll/pay-items", status_code=302)
        settings, can_edit = await _context(request)
        if status != 200:
            body = Div(flash("This pay item could not be loaded, so none of it is shown.", kind="error"),
                       empty_state_cta("Could not load the pay item", "Retry", f"/payroll/pay-items/{item_id}"))
        else:
            actions = []
            if can_edit and not item["system"]:
                verb = "restore" if item["archived"] else "archive"
                actions.append(Button(verb.capitalize(), type="button", cls="btn btn--sm btn--ghost",
                                      hx_post=f"/payroll/pay-items/{item_id}/{verb}", hx_swap="none"))
            notices = ([flash("This pay item is archived: it is no longer offered for new pay runs "
                              "or allocations.", kind="info")] if item["archived"] else [])
            body = Div(breadcrumbs([("Payroll", None), ("Pay items", "/payroll/pay-items"),
                                    (item["name"], None)]),
                       page_header(f"{item['name']} ({item['code']})", *actions), *notices,
                       _item_form(item, can_edit=can_edit))
        return await base_shell(body, title="Pay item - Celerp", nav_active="payroll_items",
                                request=request, company_settings=settings)

    @app.post("/payroll/pay-items/{item_id}/save")
    async def pay_item_save(request: Request, item_id: str):
        status, item = await _call(request, "GET", f"{ITEMS_API}/{item_id}")
        if status != 200:
            return _refused(status, item, "The pay item could not be loaded")
        body = _item_body(await request.form(), creating=False, system=item["system"])
        status, payload = await _call(request, "PATCH", f"{ITEMS_API}/{item_id}", json=body)
        if status != 200:
            return _refused(status, payload, "The pay item could not be saved")
        _settings, can_edit = await _context(request)
        return HTMLResponse(to_xml(_item_form(payload, can_edit=can_edit)),
                            headers=toast_header(f"Saved {payload['name']}", "success"))

    @app.post("/payroll/pay-items/{item_id}/{verb}")
    async def pay_item_archive(request: Request, item_id: str, verb: str):
        if verb not in ("archive", "restore"):
            return HTMLResponse("", status_code=404)
        status, payload = await _call(request, "POST", f"{ITEMS_API}/{item_id}/{verb}")
        if status != 200:
            return _refused(status, payload, f"The pay item could not be {verb}d")
        return HTMLResponse("", headers={"HX-Redirect": f"/payroll/pay-items/{item_id}"})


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


LINE_ITEM_KINDS = ("wage", "deduction", "super", "expense")


def _line_form(run_id: str, slips: list[dict], items: list[dict]) -> Form:
    def field(label, *control):
        return Div(Label(label, cls="form-label"), *control, cls="form-group")
    choices = [i for i in items if i["kind"] in LINE_ITEM_KINDS and not i["archived"]
               and i["super_type"] != "sg" and i["code"] not in ("BASE_SALARY", "BASE_HOURLY")]
    return Form(
        H3("Add a pay line", cls="section-title"),
        field("Employee", Select(*[Option(s["name"], value=s["id"]) for s in slips],
                                 name="slip_id", cls="form-input", aria_label="Employee")),
        field("Pay item", Select(*[Option(f"{i['name']} ({ITEM_KIND_LABEL.get(i['kind'], i['kind'])})",
                                          value=i["id"]) for i in choices],
                                 name="pay_item_id", cls="form-input", aria_label="Pay item")),
        field("Description (optional)", Input(type="text", name="name", cls="form-input", maxlength="200")),
        field("Hours (hourly items are paid at the employee's rate)",
              Input(type="number", name="hours", step="0.01", min="0", cls="form-input")),
        field("Amount (optional)", Input(type="number", name="amount", step="0.01", min="0", cls="form-input")),
        field("Percent (optional)", Input(type="number", name="percent", step="0.0001", min="0",
                                          max="100", cls="form-input")),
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


def _run_view(run: dict, journal: dict | None, items: list[dict] | None = None) -> Div:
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
        parts.append(_line_form(run["id"], run["payslips"], items or []))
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
            _istatus, items = await _call(request, "GET", "/api/payroll/pay-items")
            body = _run_view(run, journal if jstatus == 200 and run["status"] != "draft" else None,
                             items.get("items", []))
        return await base_shell(body, title="Pay run - Celerp", nav_active="payroll_runs",
                                request=request, company_settings=settings)

    @app.post("/payroll/pay-runs/{run_id}/lines")
    async def run_add_line(request: Request, run_id: str):
        form = await request.form()
        slip_id = _form_value(form, "slip_id")
        body = {k: v for k in ("pay_item_id", "name", "hours", "amount", "percent")
                if (v := _form_value(form, k)) is not None}
        status, payload = await _call(request, "POST",
                                      f"{RUNS_API}/{run_id}/payslips/{slip_id}/lines", json=body)
        if status != 201:
            return _error(status, payload, "The line could not be added")
        return HTMLResponse("", headers={"HX-Redirect": f"/payroll/pay-runs/{run_id}"})

    @app.post("/payroll/pay-runs/{run_id}/{action}")
    async def run_action(request: Request, run_id: str, action: str):
        if action not in {"finalise", "discard", "post", "mark-paid"}:
            return HTMLResponse("", status_code=404)
        if action == "post":
            return await _post_to_ledger(request, run_id)
        status, payload = await _call(request, "POST", f"{RUNS_API}/{run_id}/{action}")
        if status != 200:
            return _error(status, payload, f"The pay run could not be {action.replace('-', ' ')}ed")
        target = "/payroll/pay-runs" if action == "discard" else f"/payroll/pay-runs/{run_id}"
        return HTMLResponse("", headers={"HX-Redirect": target})

    async def _post_to_ledger(request: Request, run_id: str) -> HTMLResponse:
        """Post the run's journal to Celerp accounting, then record it on the run.

        This runs on the page side on purpose: in Celerp's desktop app the API
        process is not told the API's own address, so a call to the accounting
        API from inside it cannot connect, while the page side can.
        """
        status, info = await _call(request, "GET", f"{RUNS_API}/{run_id}/journal")
        if status != 200:
            return _error(status, info, "The pay run's journal could not be worked out")
        if info["status"] in ("posted", "paid"):
            return HTMLResponse("", headers={"HX-Redirect": f"/payroll/pay-runs/{run_id}"})
        if info["status"] != "finalised":
            return _error(409, {}, "Finalise the pay run before posting it")
        postings = [ledger.Posting(e["account"], Decimal(e["debit"]), Decimal(e["credit"]))
                    for e in info["entries"]]
        try:
            await ledger.prepare_accounts(request, info["default_accounts"],
                                          set(info["required_accounts"]))
            journal_id = await ledger.post_journal(request, date=info["date"], memo=info["memo"],
                                                   token=info["token"], postings=postings)
        except ledger.LedgerError as exc:
            return _error(exc.status if exc.status >= 400 else 502, {"detail": exc.detail},
                          "The journal could not be posted")
        status, payload = await _call(request, "POST", f"{RUNS_API}/{run_id}/posted",
                                      json={"journal_id": journal_id})
        if status != 200:
            # Posted in the ledger but not recorded here: posting again is safe, the
            # same token returns the same journal.
            return _error(status, payload, f"Journal {journal_id} was posted, but the pay run could "
                                           "not record it. Post again to record it.")
        return HTMLResponse("", headers={"HX-Redirect": f"/payroll/pay-runs/{run_id}"})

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
