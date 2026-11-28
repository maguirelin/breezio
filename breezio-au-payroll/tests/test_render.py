# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""The Employees page through the real UI routes, api_request and API."""
from __future__ import annotations


def test_empty_list_offers_to_add(env):
    r = env.get("/payroll")
    assert r.status_code == 200
    assert "No employees yet" in r.text
    assert "Add employee" in r.text


def test_list_shows_employee_with_masked_tfn(env):
    env.api.post("/api/payroll/employees",
                 json={"first_name": "Jo", "last_name": "Citizen", "tfn": "123456782"})
    r = env.get("/payroll")
    assert "Jo Citizen" in r.text
    assert "*** *** 782" in r.text
    assert "123456782" not in r.text


def test_unreachable_api_says_so_instead_of_an_empty_list(env):
    env.inject["/api/payroll"] = "raise"
    r = env.get("/payroll")
    assert "could not be loaded" in r.text
    assert "No employees yet" not in r.text


def test_create_blank_opens_the_new_employee(env):
    r = env.post("/payroll/create-blank")
    [row] = env.rows("aupay_employee")
    assert r.headers.get("HX-Redirect") == f"/payroll/employees/{row['id']}"


def test_fragment_route_redirects_a_direct_load(env):
    r = env.client.get("/payroll/content", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/payroll"


# ── pay runs ──

import dataclasses  # noqa: E402
import re  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

import breezio_au_payroll.routes as routes  # noqa: E402

RUN = {"period": "fortnightly", "period_start": "2026-06-26", "period_end": "2026-07-09",
       "payment_date": "2026-07-09"}


@pytest.fixture
def verified(monkeypatch):
    monkeypatch.setattr(routes, "TABLES", [
        dataclasses.replace(t, status="verified") if t.financial_year == "2026-27" else t
        for t in routes.TABLES])


def _staff(env):
    env.api.post("/api/payroll/employees", json={
        "first_name": "Jo", "last_name": "Citizen", "tfn": "123456782", "rate_unit": "hour",
        "pay_rate": "40", "ordinary_hours_per_week": "38", "pay_frequency": "fortnightly",
        "bank_bsb": "062-000", "bank_account": "12345678"})


def _create(env):
    r = env.post("/payroll/pay-runs/create", data=RUN)
    assert r.status_code == 200, r.headers
    return r.headers["HX-Redirect"]


def test_pay_runs_page_offers_the_form_when_empty(env):
    r = env.get("/payroll/pay-runs")
    assert r.status_code == 200
    assert "New pay run" in r.text and "No pay runs yet" in r.text


def test_create_from_the_form_and_review_the_draft(env):
    _staff(env)
    url = _create(env)
    assert url.startswith("/payroll/pay-runs/")
    page = env.get(url).text
    assert "Jo Citizen" in page and "3,040.00" in page and "610.00" in page
    assert "unverified" not in page          # FY2026-27 is verified: no warning
    assert "Add a pay line" in page and "Finalise" in page
    assert "Payslip PDF" not in page         # not issued for a draft
    listing = env.get("/payroll/pay-runs").text
    assert "badge--draft" in listing and "2,430.00" in listing


def test_create_without_employees_shows_the_reason(env):
    r = env.post("/payroll/pay-runs/create", data=RUN)
    assert r.status_code == 422
    assert "No active employees" in r.headers["HX-Trigger"]


def test_add_a_line_from_the_form(env):
    _staff(env)
    url = _create(env)
    run = env.api.get("/api/payroll" + url.removeprefix("/payroll")).json()
    r = env.post(f"{url}/lines", data={"slip_id": run["payslips"][0]["id"], "category": "allowance",
                                       "name": "Tool allowance", "amount": "20"})
    assert r.headers.get("HX-Redirect") == url
    assert "Tool allowance" in env.get(url).text


def test_finalise_post_and_download(env, verified):
    env.api.put("/api/payroll/settings", json={
        "payer_name": "Breezio Pty Ltd", "aba_bank_code": "CBA", "aba_user_id": "123456",
        "aba_bsb": "062-111", "aba_account_number": "87654321"})
    _staff(env)
    url = _create(env)
    assert env.post(f"{url}/finalise").headers.get("HX-Redirect") == url
    page = env.get(url).text
    assert "badge--approved" in page and "Post to ledger" in page and "Ledger journal" in page
    assert env.post(f"{url}/post").headers.get("HX-Redirect") == url
    assert "je:1" in env.get(url).text
    aba = env.get(f"{url}/aba")
    assert aba.status_code == 200 and aba.text.startswith("0")
    slip = env.api.get("/api/payroll" + url.removeprefix("/payroll")).json()["payslips"][0]
    pdf = env.get(f"{url}/payslips/{slip['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_finalise_refusal_is_shown_as_a_toast(env):
    _staff(env)
    r = env.post("/payroll/pay-runs/create", data={**RUN, "period_start": "2025-07-31",
                                                   "period_end": "2025-08-13",
                                                   "payment_date": "2025-08-14"})
    url = r.headers["HX-Redirect"]
    assert "unverified" in env.get(url).text  # FY2025-26 is not verified: the warning shows
    r = env.post(f"{url}/finalise")
    assert r.status_code == 409 and "unverified" in r.headers["HX-Trigger"]


def test_unreachable_api_on_the_runs_page_says_so(env):
    env.inject["/api/payroll/pay-runs"] = "raise"
    r = env.get("/payroll/pay-runs")
    assert "could not be loaded" in r.text and "No pay runs yet" not in r.text


def test_every_class_the_module_uses_exists_in_core():
    """Rule 2: a module ships no CSS, so each class it names must be one Celerp
    already styles, or one core's own components and scripts emit (such as the
    js-table hook the table script looks for)."""
    import ui
    core = Path(ui.__file__).resolve().parent
    css = (core / "static" / "app.css").read_text(encoding="utf-8")
    css += "".join(f.read_text(encoding="utf-8", errors="ignore")
                   for pattern in ("**/*.py", "**/*.js") for f in core.glob(pattern)
                   if "test" not in f.name).replace('"', " .").replace("'", " .")
    source = (Path(__file__).resolve().parents[1] / "breezio_au_payroll" / "ui_routes.py").read_text()
    classes = set()
    for value in re.findall(r'cls=f?"([^"{}]+)"', source):
        classes.update(value.split())
    classes.update(re.findall(r'"(badge--[a-z-]+)"', source))
    missing = sorted(c for c in classes if not re.search(rf"\.{re.escape(c)}(?![\w-])", css))
    assert missing == [], missing


# ── employee page (tabs) ──

DETAILS = {"first_name": "Jo", "last_name": "Citizen", "email": "jo@example.com",
           "date_of_birth": "1990-02-03", "gender": "F", "start_date": "2026-07-01", "end_date": "",
           "employment_category": "permanent", "employment_basis": "P", "award_code": "MA000004",
           "classification": "Retail Employee Level 1", "payslip_delivery": "email",
           "payslip_email": "jo@example.com"}
SALARY = {"rate_unit": "hour", "pay_rate": "35.50", "pay_frequency": "weekly",
          "ordinary_hours_per_week": "30", "wage_gl_account": ""}
TAXES = {"tfn_status": "not_provided", "tfn": "", "residency": "resident",
         "tax_free_threshold": "on", "tax_free_threshold__shown": "1", "medicare_variation": "none",
         "study_loan__shown": "1", "income_type": "SAW", "country_code": "au",
         "withholding_variation_rate": "", "tax_offsets_annual": "0", "extra_tax_per_pay": "0"}
BANK = {"bank_bsb": "062-000", "bank_account": "", "bank_account_name": "JO CITIZEN"}
SUPER = {"super_fund_usi": "STA0100AU", "super_fund_abn": "", "super_member_number": "123"}


def _blank(env) -> str:
    env.post("/payroll/create-blank")
    return str(env.rows("aupay_employee")[0]["id"])


def _save(env, eid, tab, data):
    return env.post(f"/payroll/employees/{eid}/save?tab={tab}", data=data)


def _items(env):
    return {i["code"]: i for i in env.api.get("/api/payroll/pay-items").json()["items"]}


def test_the_list_links_to_each_employee(env):
    eid = _blank(env)
    assert f'href="/payroll/employees/{eid}"' in env.get("/payroll").text


def test_every_tab_renders(env):
    eid = _blank(env)
    expected = {"details": ">Personal</h3>", "salary": ">Pay details</h3>",
                "leave": ">Leave balances</h3>", "deductions": "Allocated deductions pay items",
                "super": ">Super fund</h3>", "expenses": "Allocated expenses pay items",
                "taxes": ">Tax table calculations</h3>", "bank": ">Bank account</h3>",
                "standard": ">Standard pay</h3>", "history": "Year to date"}
    for tab, marker in expected.items():
        page = env.get(f"/payroll/employees/{eid}?tab={tab}")
        assert page.status_code == 200, tab
        assert marker in page.text, tab
        assert 'class="tab-link tab-link--active"' in page.text


def test_saving_each_tab_updates_only_its_fields(env):
    eid = _blank(env)
    r = _save(env, eid, "details", DETAILS)
    assert r.status_code == 200, r.headers
    assert "Saved Jo Citizen" in r.headers["HX-Trigger"]
    assert _save(env, eid, "salary", SALARY).status_code == 200
    assert _save(env, eid, "super", SUPER).status_code == 200
    r = _save(env, eid, "taxes", {**TAXES, "tfn": "123 456 782"})
    assert "On file: *** *** 782" in r.text and "123456782" not in r.text
    r = _save(env, eid, "bank", {**BANK, "bank_account": "12345678"})
    assert "On file: ***678" in r.text and "12345678" not in r.text
    [row] = env.rows("aupay_employee")
    assert (row["first_name"], row["gender"], row["employment_basis"]) == ("Jo", "F", "P")
    assert (row["pay_frequency"], str(row["pay_rate"]), row["country_code"]) == ("weekly", "35.5000", "AU")
    assert row["tfn_status"] == "provided" and row["super_fund_usi"] == "STA0100AU"
    assert row["tax_free_threshold"] is True and row["study_loan"] is False


def test_salary_tab_shows_the_derived_hourly_rate(env):
    eid = _blank(env)
    _save(env, eid, "salary", {"rate_unit": "annual", "pay_rate": "73112", "pay_frequency": "weekly",
                               "ordinary_hours_per_week": "38", "wage_gl_account": ""})
    page = env.get(f"/payroll/employees/{eid}?tab=salary").text
    assert "Hourly rate: $37.0000" in page and "Hours in a pay cycle: 38" in page


def test_blank_secret_fields_keep_what_is_on_file(env):
    eid = _blank(env)
    _save(env, eid, "taxes", {**TAXES, "tfn": "123456782"})
    _save(env, eid, "bank", {**BANK, "bank_account": "12345678"})
    before = env.rows("aupay_employee")[0]
    _save(env, eid, "taxes", {**TAXES, "tfn_status": "provided"})
    _save(env, eid, "bank", BANK)
    after = env.rows("aupay_employee")[0]
    assert after["tfn_cipher"] == before["tfn_cipher"]
    assert after["bank_account_cipher"] == before["bank_account_cipher"]


def test_an_unticked_box_is_saved_as_no(env):
    eid = _blank(env)
    form = {k: v for k, v in TAXES.items() if k != "tax_free_threshold"}
    _save(env, eid, "taxes", form)
    assert env.rows("aupay_employee")[0]["tax_free_threshold"] is False


def test_a_rejected_save_keeps_the_form_and_says_why(env):
    eid = _blank(env)
    r = _save(env, eid, "taxes", {**TAXES, "tfn": "123456789"})
    assert r.status_code == 422 and r.text == ""      # nothing swapped: the typed values stay
    assert "not a valid tax file number" in r.headers["HX-Trigger"]


def test_allocate_set_standard_and_remove_a_pay_item(env):
    eid = _blank(env)
    env.api.post("/api/payroll/pay-items", json={
        "code": "UNION", "name": "Union fees", "kind": "deduction", "category": "deduction"})
    union = _items(env)["UNION"]
    r = env.post(f"/payroll/employees/{eid}/items?tab=deductions",
                 data={"pay_item_id": union["id"], "standard_amount": "12.50"})
    assert r.headers.get("HX-Redirect") == f"/payroll/employees/{eid}?tab=deductions"
    page = env.get(f"/payroll/employees/{eid}?tab=deductions").text
    assert "Union fees" in page
    [alloc] = [a for a in env.api.get(f"/api/payroll/employees/{eid}/pay-items").json()["items"]
               if a["pay_item"]["code"] == "UNION"]
    env.post(f"/payroll/employees/{eid}/items/{alloc['id']}?tab=deductions",
             data={"standard_amount": "20"})
    standard = env.api.get(f"/api/payroll/employees/{eid}/standard-pay").json()
    assert any(l["code"] == "UNION" and l["amount"] == "20.00" for l in standard["lines"])
    env.post(f"/payroll/employees/{eid}/items/{alloc['id']}/remove?tab=deductions")
    assert "Union fees" not in env.get(f"/payroll/employees/{eid}?tab=deductions").text.split("Add pay item")[0]


def test_leave_adjustment_from_the_page(env):
    eid = _blank(env)
    r = env.post(f"/payroll/employees/{eid}/leave", data={
        "leave_type": "annual", "kind": "carry_over", "hours": "5.846", "effective_date": "2026-06-30",
        "note": "From previous payroll"})
    assert r.headers.get("HX-Redirect") == f"/payroll/employees/{eid}?tab=leave"
    page = env.get(f"/payroll/employees/{eid}?tab=leave").text
    assert "From previous payroll" in page and "5.846" in page


def test_pay_history_saves_a_month(env):
    eid = _blank(env)
    items = _items(env)
    hist = env.api.get(f"/api/payroll/employees/{eid}/pay-history", params={"month": "2026-07-01"}).json()
    form = {"month": "2026-07-01"}
    for i, entry in enumerate(hist["entries"]):
        form[f"pay_item_id_{i}"] = entry["pay_item"]["id"]
        form[f"hours_{i}"] = "0"
        form[f"amount_{i}"] = "5000" if entry["pay_item"]["code"] == "BASE_HOURLY" else "0"
    r = env.post(f"/payroll/employees/{eid}/history", data=form)
    assert r.headers.get("HX-Redirect") == f"/payroll/employees/{eid}?tab=history&month=2026-07"
    page = env.get(f"/payroll/employees/{eid}?tab=history&month=2026-07").text
    assert 'value="5000.00"' in page and "5,000.00" in page
    assert items["BASE_HOURLY"]["id"]


def test_an_unknown_employee_goes_back_to_the_list(env):
    r = env.client.get("/payroll/employees/not-an-id", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/payroll"


def test_an_edited_employee_is_paid_from_their_new_rate(env):
    eid = _blank(env)
    _save(env, eid, "salary", SALARY)
    _save(env, eid, "taxes", {**TAXES, "tfn": "123456782"})
    run = env.api.post("/api/payroll/pay-runs", json={
        "period": "weekly", "period_start": "2026-07-03", "period_end": "2026-07-09",
        "payment_date": "2026-07-09"}).json()
    assert run["payslips"][0]["gross"] == "1065.00"   # 30 h x $35.50


def test_archive_and_restore_from_the_page(env):
    eid = _blank(env)
    r = env.post(f"/payroll/employees/{eid}/archive")
    assert r.headers["HX-Redirect"] == f"/payroll/employees/{eid}"
    assert "is archived" in env.get(f"/payroll/employees/{eid}").text
    env.post(f"/payroll/employees/{eid}/restore")
    assert env.rows("aupay_employee")[0]["archived_at"] is None


# ── pay item settings ──

NEW_ITEM = {"code": "wcomp", "name": "Workers compensation", "kind": "expense", "category": "expense",
            "stp_subtype": "", "wage_basis": "hourly", "rate_multiplier": "1", "leave_type": "",
            "super_type": "", "calc_method": "percent", "default_amount": "", "default_percent": "2",
            "taxable__shown": "1", "is_ote__shown": "1", "gl_account": "6130", "liability_account": "2196"}


TYPICAL = {
    "wage": ["Advance", "Annual Leave Loading", "Annual Leave Pay", "Back Pay", "Base Hourly", "Base Salary",
             "Bonus", "Car Allowance", "CDEP Payments", "Christmas Bonus", "Commission",
             "Leave Without Pay", "Long Service Leave", "Overtime (1.5x)", "Overtime (2x)",
             "Personal Leave Pay", "Travel Allowance", "Unused Annual Leave", "Unused Long Service Leave"],
    "super": ["Employee Additional", "Employer Additional", "Productivity Superannuation",
              "Redundancy Superannuation", "Salary Sacrifice", "Spouse", "Superannuation Guarantee"],
    "deduction": ["Advance Repayment", "Employee Purchase", "One-Time Deduction", "Union Fee"],
    "expense": ["WorkCover"],
}


def test_pay_items_page_lists_the_typical_items_by_type(env):
    page = env.get("/payroll/pay-items").text                  # opens on Wages and salary
    for name in TYPICAL["wage"]:
        assert f">{name}</a>" in page, name
    assert "PAYG Withholding" not in page and "Create wage pay item" in page
    assert "Hourly (x1.5)" in page and ">Pay basis<" in page and "ATO reporting category" in page
    for kind in ("super", "deduction", "expense"):
        tab = env.get(f"/payroll/pay-items?kind={kind}").text
        for name in TYPICAL[kind]:
            assert f">{name}</a>" in tab, name
    supers = env.get("/payroll/pay-items?kind=super").text
    assert "Employee additional (deduction)" in supers and "Productivity (expense)" in supers
    assert "Create super pay item" in supers


def test_tax_tab_sets_the_payg_payables_account(env):
    page = env.get("/payroll/pay-items?kind=tax").text
    assert "Linked payables account" in page and "Tax table revision date: 2026-07-01" in page
    payg = {i["code"]: i for i in env.api.get("/api/payroll/pay-items").json()["items"]}["PAYG"]
    r = env.post(f"/payroll/pay-items/{payg['id']}/save", data={"liability_account": "2141"})
    assert r.status_code == 200, r.headers
    assert env.api.get(f"/api/payroll/pay-items/{payg['id']}").json()["liability_account"] == "2141"


def test_name_for_pay_slip(env):
    url = env.post("/payroll/pay-items/create", data={**NEW_ITEM, "payslip_name": "WorkCover levy"}
                   ).headers["HX-Redirect"]
    assert "WorkCover levy" in env.get("/payroll/pay-items?kind=expense").text
    assert 'value="WorkCover levy"' in env.get(url).text


def test_create_a_pay_item_from_the_form(env):
    r = env.post("/payroll/pay-items/create", data=NEW_ITEM)
    assert r.status_code == 200, r.headers
    url = r.headers["HX-Redirect"]
    page = env.get(url).text
    assert "Workers compensation (WCOMP)" in page
    [row] = env.rows("aupay_pay_item", code="WCOMP")
    assert (row["kind"], row["calc_method"], str(row["default_percent"])) == ("expense", "percent", "2.0000")
    assert (row["taxable"], row["is_ote"], row["gl_account"]) == (False, False, "6130")
    listing = env.get("/payroll/pay-items?kind=expense").text
    assert "Workers compensation" in listing and "Percent (2%)" in listing


def test_a_duplicate_code_is_refused_with_the_reason(env):
    env.post("/payroll/pay-items/create", data=NEW_ITEM)
    r = env.post("/payroll/pay-items/create", data=NEW_ITEM)
    assert r.status_code == 409 and "already exists" in r.headers["HX-Trigger"]
    r = env.post("/payroll/pay-items/create", data={**NEW_ITEM, "code": "WORKCOVER"})
    assert r.status_code == 409      # the starter WorkCover item already uses that code


def test_edit_a_pay_item(env):
    url = env.post("/payroll/pay-items/create", data=NEW_ITEM).headers["HX-Redirect"]
    item_id = url.rsplit("/", 1)[1]
    r = env.post(f"{url}/save", data={**{k: v for k, v in NEW_ITEM.items() if k != "code"},
                                      "default_percent": "2.5", "name": "Workers comp"})
    assert r.status_code == 200 and "Saved Workers comp" in r.headers["HX-Trigger"]
    assert 'value="2.5"' in r.text
    assert env.api.get(f"/api/payroll/pay-items/{item_id}").json()["default_percent"] == 2.5


def test_automatic_items_only_change_name_and_accounts(env):
    items = {i["code"]: i for i in env.api.get("/api/payroll/pay-items").json()["items"]}
    sg = items["SG"]
    page = env.get(f"/payroll/pay-items/{sg['id']}").text
    assert "Calculated automatically for every employee" in page and ">Archive<" not in page
    r = env.post(f"/payroll/pay-items/{sg['id']}/save",
                 data={"name": "Super guarantee", "gl_account": "6111", "liability_account": "",
                       "stp_subtype": "", "kind": "wage"})
    assert r.status_code == 200
    item = env.api.get(f"/api/payroll/pay-items/{sg['id']}").json()
    assert (item["name"], item["gl_account"], item["kind"]) == ("Super guarantee", "6111", "super")
    assert env.api.patch(f"/api/payroll/pay-items/{sg['id']}", json={"kind": "wage"}).status_code == 409
    assert env.api.post(f"/api/payroll/pay-items/{sg['id']}/archive").status_code == 409


def test_archive_and_restore_a_pay_item(env):
    url = env.post("/payroll/pay-items/create", data=NEW_ITEM).headers["HX-Redirect"]
    assert env.post(f"{url}/archive").headers["HX-Redirect"] == url
    assert "is archived" in env.get(url).text
    assert "Workers compensation" not in env.get("/payroll/pay-items?kind=expense").text
    assert "Workers compensation" in env.get("/payroll/pay-items?kind=expense&show=archived").text
    env.post(f"{url}/restore")
    assert "Workers compensation" in env.get("/payroll/pay-items?kind=expense").text


def test_unreachable_api_on_the_pay_items_page_says_so(env):
    env.inject["/api/payroll/pay-items"] = "raise"
    r = env.get("/payroll/pay-items")
    assert "could not be loaded" in r.text and "New pay item" not in r.text
