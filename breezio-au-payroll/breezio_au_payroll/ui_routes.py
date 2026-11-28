# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""UI for breezio-au-payroll: the employee list.

Rendering is separate from fetching (`_list_view` takes plain data), every
fragment goes through `to_xml`, every class is one core already styles, and the
API is reached only through `api_request`. A list that cannot be loaded says so
instead of showing an empty list.
"""
from __future__ import annotations

import logging

from fasthtml.common import Button, Div, Script, Table, Tbody, Td, Th, Thead, Tr, to_xml
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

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
        Td(item["name"]),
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


def _list_view(items: list[dict], *, can_edit: bool, error: str | None = None) -> Div:
    actions = []
    if can_edit:
        actions.append(Button("Add employee", type="button", cls="btn btn--primary",
                              hx_post="/payroll/create-blank", hx_swap="none"))
    return Div(
        breadcrumbs([("Payroll", None), ("Employees", None)]),
        page_header("Employees", *actions),
        _content(items, can_edit=can_edit, error=error),
        Script(ENHANCED_TABLE_JS))


def setup_ui_routes(app) -> None:
    """Entry point the module loader calls to register UI pages."""

    @app.get("/payroll")
    async def payroll_page(request: Request):
        status, payload = await _call(request, "GET", API)
        if status == 401:
            return RedirectResponse("/login", status_code=302)
        if status == 403:
            return RedirectResponse("/dashboard", status_code=302)
        settings, can_edit = await _context(request)
        body = _list_view(payload.get("items", []), can_edit=can_edit,
                          error=None if status == 200 else LIST_ERROR)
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
        return HTMLResponse("", headers={"HX-Redirect": "/payroll"})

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
