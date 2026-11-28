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


# ── employee edit page ──

FORM = {"first_name": "Jo", "last_name": "Citizen", "email": "jo@example.com",
        "date_of_birth": "1990-02-03", "start_date": "2026-07-01", "end_date": "",
        "employment_basis": "P", "residency": "resident", "tax_free_threshold": "on",
        "medicare_variation": "none", "tfn_status": "not_provided", "tfn": "",
        "income_type": "SAW", "country_code": "au", "pay_frequency": "weekly",
        "rate_unit": "hour", "pay_rate": "35.50", "ordinary_hours_per_week": "30",
        "award_code": "MA000004", "classification": "Retail Employee Level 1",
        "super_fund_usi": "STA0100AU", "super_fund_abn": "", "super_member_number": "123",
        "bank_bsb": "062-000", "bank_account": "", "bank_account_name": "JO CITIZEN"}


def _blank(env) -> str:
    env.post("/payroll/create-blank")
    return str(env.rows("aupay_employee")[0]["id"])


def test_the_list_links_to_each_employee(env):
    eid = _blank(env)
    assert f'href="/payroll/employees/{eid}"' in env.get("/payroll").text


def test_edit_page_shows_every_section(env):
    eid = _blank(env)
    page = env.get(f"/payroll/employees/{eid}").text
    for heading in ("Personal", "Tax", "Pay", "Superannuation", "Bank"):
        assert f">{heading}</h3>" in page
    assert "Not on file" in page and "Save" in page


def test_saving_the_form_updates_the_employee(env):
    eid = _blank(env)
    r = env.post(f"/payroll/employees/{eid}/save",
                 data={**FORM, "tfn": "123 456 782", "bank_account": "12345678"})
    assert r.status_code == 200, r.headers
    assert "Saved Jo Citizen" in r.headers["HX-Trigger"]
    assert "On file: *** *** 782" in r.text and "On file: ***678" in r.text
    assert "123456782" not in r.text and "12345678" not in r.text
    [row] = env.rows("aupay_employee")
    assert (row["first_name"], row["employment_basis"], row["pay_frequency"]) == ("Jo", "P", "weekly")
    assert (str(row["pay_rate"]), row["country_code"], row["tfn_status"]) == ("35.5000", "AU", "provided")
    assert row["tax_free_threshold"] is True and row["study_loan"] is False


def test_blank_secret_fields_keep_what_is_on_file(env):
    eid = _blank(env)
    env.post(f"/payroll/employees/{eid}/save",
             data={**FORM, "tfn": "123456782", "bank_account": "12345678"})
    before = env.rows("aupay_employee")[0]
    env.post(f"/payroll/employees/{eid}/save",
             data={**FORM, "tfn_status": "provided", "first_name": "Joanne"})
    after = env.rows("aupay_employee")[0]
    assert after["first_name"] == "Joanne"
    assert after["tfn_cipher"] == before["tfn_cipher"]
    assert after["bank_account_cipher"] == before["bank_account_cipher"]


def test_an_unticked_box_is_saved_as_no(env):
    eid = _blank(env)
    form = {k: v for k, v in FORM.items() if k != "tax_free_threshold"}
    env.post(f"/payroll/employees/{eid}/save", data=form)
    assert env.rows("aupay_employee")[0]["tax_free_threshold"] is False


def test_a_rejected_save_keeps_the_form_and_says_why(env):
    eid = _blank(env)
    r = env.post(f"/payroll/employees/{eid}/save", data={**FORM, "tfn": "123456789"})
    assert r.status_code == 422 and r.text == ""      # nothing swapped: the typed values stay
    assert "not a valid tax file number" in r.headers["HX-Trigger"]
    assert env.rows("aupay_employee")[0]["first_name"] == "New"


def test_archive_and_restore_from_the_page(env):
    eid = _blank(env)
    r = env.post(f"/payroll/employees/{eid}/archive")
    assert r.headers["HX-Redirect"] == f"/payroll/employees/{eid}"
    assert "is archived" in env.get(f"/payroll/employees/{eid}").text
    assert "New employee" in env.get("/payroll?show=archived").text
    env.post(f"/payroll/employees/{eid}/restore")
    assert env.rows("aupay_employee")[0]["archived_at"] is None


def test_an_unknown_employee_goes_back_to_the_list(env):
    r = env.client.get("/payroll/employees/not-an-id", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/payroll"


def test_an_edited_employee_is_paid_from_their_new_rate(env):
    eid = _blank(env)
    env.post(f"/payroll/employees/{eid}/save", data={**FORM, "tfn": "123456782"})
    run = env.api.post("/api/payroll/pay-runs", json={
        "period": "weekly", "period_start": "2026-07-03", "period_end": "2026-07-09",
        "payment_date": "2026-07-09"}).json()
    assert run["payslips"][0]["gross"] == "1065.00"   # 30 h x $35.50
