# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""Pay runs end to end: draft, edit, finalise, journal, post, bank file, payslip.

FY2026-27 is verified, so its runs can be finalised. FY2025-26 is not, and a
real pay run must refuse it; that refusal is tested with a 2025 payment date.
The `verified` fixture is kept for tests that must not depend on which shipped
tables are verified.
"""
from __future__ import annotations

import dataclasses
from datetime import date

import pytest

import breezio_au_payroll.routes as routes
from breezio_au_payroll import payrun

API = "/api/payroll"
TFN = "123456782"
RUN = {"period": "fortnightly", "period_start": "2026-06-26", "period_end": "2026-07-09",
       "payment_date": "2026-07-09"}


@pytest.fixture
def verified(monkeypatch):
    tables = [dataclasses.replace(t, status="verified") if t.financial_year == "2026-27" else t
              for t in routes.TABLES]
    monkeypatch.setattr(routes, "TABLES", tables)


def _employee(env, **kw):
    body = {"first_name": "Jo", "last_name": "Citizen", "tfn": TFN, "pay_frequency": "fortnightly",
            "employment_basis": "F", "rate_unit": "hour", "pay_rate": "40",
            "ordinary_hours_per_week": "38", "bank_bsb": "062-000", "bank_account": "12345678",
            "bank_account_name": "JO CITIZEN", "super_fund_usi": "STA0100AU", **kw}
    r = env.api.post(f"{API}/employees", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _post(env, run_id):
    """Post to the ledger the way the pay run page does (the only side that can
    reach Celerp accounting in the desktop app)."""
    return env.post(f"/payroll/pay-runs/{run_id}/post")


def _run(env, **kw):
    r = env.api.post(f"{API}/pay-runs", json={**RUN, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_a_draft_run_pays_ordinary_hours(env):
    _employee(env)
    run = _run(env)
    [slip] = run["payslips"]
    assert run["status"] == "draft" and run["table_year"] == "2026-27"
    assert slip["lines"][0]["hours"] == "76" and slip["lines"][0]["amount"] == "3040.00"
    # FY2026-27 Scale 2: weekly 1520.99 -> 0.32 x 1520.99 - 181.7319 = 304.98 -> 305 x 2
    assert (slip["gross"], slip["payg"], slip["net"], slip["super_guarantee"]) == (
        "3040.00", "610.00", "2430.00", "364.80")


def test_an_annual_salary_is_split_by_period(env):
    _employee(env, rate_unit="annual", pay_rate="78000")
    [slip] = _run(env)["payslips"]
    assert slip["gross"] == "3000.00"


def test_only_employees_on_the_runs_frequency_are_included(env):
    _employee(env)
    _employee(env, first_name="Weekly", pay_frequency="weekly")
    assert _run(env)["employees"] == 1


def test_no_employees_is_refused(env):
    r = env.api.post(f"{API}/pay-runs", json=RUN)
    assert r.status_code == 422


def test_editing_lines_recalculates(env):
    _employee(env)
    run = _run(env)
    slip = run["payslips"][0]
    r = env.api.post(f"{API}/pay-runs/{run['id']}/payslips/{slip['id']}/lines",
                     json={"code": "UNION", "name": "Union fees", "category": "deduction", "amount": "50"})
    assert r.status_code == 201, r.text
    slip = r.json()["payslips"][0]
    assert slip["net"] == "2380.00" and slip["deductions"] == "50.00"
    line_id = next(l["id"] for l in slip["lines"] if l["code"] == "BASE_HOURLY")
    r = env.api.patch(f"{API}/pay-runs/{run['id']}/payslips/{slip['id']}/lines/{line_id}",
                      json={"hours": "80"})
    assert r.json()["payslips"][0]["gross"] == "3200.00"
    union = next(l["id"] for l in slip["lines"] if l["code"] == "UNION")
    r = env.api.delete(f"{API}/pay-runs/{run['id']}/payslips/{slip['id']}/lines/{union}")
    assert r.json()["payslips"][0]["deductions"] == "0.00"


def test_finalise_refuses_an_unverified_table(env):
    _employee(env)
    run = _run(env, period_start="2025-07-31", period_end="2025-08-13", payment_date="2025-08-14")
    r = env.api.post(f"{API}/pay-runs/{run['id']}/finalise")
    assert r.status_code == 409 and "unverified" in r.json()["detail"]
    assert env.api.get(f"{API}/pay-runs/{run['id']}").json()["status"] == "draft"


def test_a_problem_shows_on_the_payslip_and_blocks_finalising(env, verified):
    _employee(env, study_loan=True)
    run = _run(env, payment_date="2025-08-14", period_start="2025-08-01", period_end="2025-08-14")
    assert "Schedule 8" in run["payslips"][0]["error"]
    assert run["errors"] == 1
    r = env.api.post(f"{API}/pay-runs/{run['id']}/finalise")
    assert r.status_code == 409


def test_finalised_runs_are_locked(env, verified):
    _employee(env)
    run = _run(env)
    slip = run["payslips"][0]
    r = env.api.post(f"{API}/pay-runs/{run['id']}/finalise")
    assert r.status_code == 200 and r.json()["status"] == "finalised"
    r = env.api.post(f"{API}/pay-runs/{run['id']}/payslips/{slip['id']}/lines", json={"amount": "10"})
    assert r.status_code == 409
    assert env.api.post(f"{API}/pay-runs/{run['id']}/discard").status_code == 409


def test_journal_balances_and_posts_once(env, verified):
    _employee(env)
    run = _run(env)
    slip = run["payslips"][0]
    env.api.post(f"{API}/pay-runs/{run['id']}/payslips/{slip['id']}/lines",
                 json={"code": "UNION", "category": "deduction", "amount": "50"})
    env.api.post(f"{API}/pay-runs/{run['id']}/finalise")
    entries = env.api.get(f"{API}/pay-runs/{run['id']}/journal").json()["entries"]
    assert {(e["account"], e["debit"], e["credit"]) for e in entries} == {
        ("6100", "3040.00", "0.00"), ("6110", "364.80", "0.00"),
        ("2130", "0.00", "610.00"), ("2160", "0.00", "364.80"),
        ("2170", "0.00", "2380.00"), ("2190", "0.00", "50.00")}

    assert env.api.post(f"{API}/pay-runs/{run['id']}/mark-paid").status_code == 409
    r = _post(env, run["id"])
    assert r.headers.get("HX-Redirect") == f"/payroll/pay-runs/{run['id']}", r.headers
    posted = env.api.get(f"{API}/pay-runs/{run['id']}").json()
    assert posted["status"] == "posted" and posted["journal_id"] == "je:1"
    assert sorted(env.ledger["created"]) == ["2160", "2170", "2190", "6100", "6110"]
    _post(env, run["id"])
    assert env.api.get(f"{API}/pay-runs/{run['id']}").json()["journal_id"] == "je:1"
    assert len(env.ledger["journals"]) == 1
    assert env.api.post(f"{API}/pay-runs/{run['id']}/mark-paid").json()["status"] == "paid"


def test_posting_needs_a_finalised_run(env):
    _employee(env)
    run = _run(env)
    assert _post(env, run["id"]).status_code == 409
    assert env.api.post(f"{API}/pay-runs/{run['id']}/posted", json={"journal_id": "x"}).status_code == 409
    assert env.ledger["journals"] == {}


def test_posting_says_so_when_accounting_is_unreachable(env, verified):
    _employee(env)
    run = _run(env)
    env.api.post(f"{API}/pay-runs/{run['id']}/finalise")
    env.inject["/accounting"] = "raise"
    r = _post(env, run["id"])
    assert r.status_code == 503 and "accounting" in r.headers["HX-Trigger"]
    assert env.api.get(f"{API}/pay-runs/{run['id']}").json()["status"] == "finalised"


def test_a_custom_account_must_already_exist(env, verified):
    env.api.put(f"{API}/settings", json={"gl_accounts": {"wages": "6999"}})
    _employee(env)
    run = _run(env)
    env.api.post(f"{API}/pay-runs/{run['id']}/finalise")
    r = _post(env, run["id"])
    assert r.status_code == 422 and "6999" in r.headers["HX-Trigger"]


def test_super_stops_at_the_annual_base_across_runs(env, verified):
    _employee(env, pay_frequency="monthly", rate_unit="annual", pay_rate="3000000")
    expected = {"07": "30000.00",   # 250,000 x 12%, under the base
                "08": "2499.60",    # only 270,830 - 250,000 = 20,830 counts
                "09": "0.00"}       # base reached for 2026-27
    for month, sg in expected.items():
        run = _run(env, period="monthly", period_start=f"2026-{month}-01",
                   period_end=f"2026-{month}-28", payment_date=f"2026-{month}-28")
        assert run["payslips"][0]["super_guarantee"] == sg, month
        assert env.api.post(f"{API}/pay-runs/{run['id']}/finalise").status_code == 200


def test_cap_period_start():
    fy27 = next(t for t in routes.TABLES if t.financial_year == "2026-27")
    fy26 = next(t for t in routes.TABLES if t.financial_year == "2025-26")
    assert payrun.cap_period_start(date(2027, 5, 17), fy27) == date(2026, 7, 1)
    assert payrun.cap_period_start(date(2026, 2, 10), fy26) == date(2026, 1, 1)


def test_bank_file_and_payslip(env, verified):
    env.api.put(f"{API}/settings", json={
        "payer_name": "Breezio Pty Ltd", "abn": "51824753556", "aba_bank_code": "cba",
        "aba_user_name": "BREEZIO", "aba_user_id": "123456", "aba_bsb": "062-111",
        "aba_account_number": "87654321", "aba_account_name": "BREEZIO PTY LTD"})
    _employee(env)
    run = _run(env)
    assert env.api.get(f"{API}/pay-runs/{run['id']}/aba").status_code == 409
    env.api.post(f"{API}/pay-runs/{run['id']}/finalise")
    r = env.api.get(f"{API}/pay-runs/{run['id']}/aba")
    assert r.status_code == 200, r.text
    records = r.text.split("\r\n")[:-1]
    assert [rec[0] for rec in records] == ["0", "1", "7"]
    assert all(len(rec) == 120 for rec in records)
    assert records[1][1:8] == "062-000" and records[1][20:30] == "0000243000"
    assert "12345678" in records[1]
    pdf = env.api.get(f"{API}/pay-runs/{run['id']}/payslips/{run['payslips'][0]['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_another_company_cannot_see_a_pay_run(env):
    _employee(env)
    run = _run(env)
    with env.as_company(env.other_company_id):
        assert env.api.get(f"{API}/pay-runs/{run['id']}").status_code == 404
        assert env.api.get(f"{API}/pay-runs").json()["items"] == []


# ── 0.3.0: salaried staff, leave, standard pay, employer costs ──

def _salaried(env, **kw):
    return _employee(env, rate_unit="annual", pay_rate="73112", pay_frequency="weekly",
                     ordinary_hours_per_week="38", **kw)


def _items(env):
    return {i["code"]: i for i in env.api.get(f"{API}/pay-items").json()["items"]}


WEEK = {"period": "weekly", "period_start": "2026-07-03", "period_end": "2026-07-09",
        "payment_date": "2026-07-09"}


def test_new_employees_get_the_default_allocation(env):
    e = _salaried(env)
    codes = [a["pay_item"]["code"] for a in env.api.get(f"{API}/employees/{e['id']}/pay-items").json()["items"]]
    assert codes == ["BASE_SALARY", "ANNUAL_LEAVE", "PERSONAL_LEAVE", "LWOP", "BONUS", "PAYG", "SG"]


def test_salaried_pay_and_derived_hourly_rate(env):
    e = _salaried(env)
    assert e["hourly_rate"] == 37.0 and e["hours_per_pay"] == 38.0
    [slip] = _run(env, **WEEK)["payslips"]
    [base] = slip["lines"]
    assert (base["code"], base["amount"], base["hours"], base["auto"]) == ("BASE_SALARY", "1406.00", "38", True)


def test_annual_leave_moves_pay_from_base_salary(env):
    e = _salaried(env)
    run = _run(env, **WEEK)
    slip = run["payslips"][0]
    r = env.api.post(f"{API}/pay-runs/{run['id']}/payslips/{slip['id']}/lines",
                     json={"pay_item_id": _items(env)["ANNUAL_LEAVE"]["id"], "hours": "7.6"})
    slip = r.json()["payslips"][0]
    base = next(l for l in slip["lines"] if l["code"] == "BASE_SALARY")
    leave = next(l for l in slip["lines"] if l["code"] == "ANNUAL_LEAVE")
    assert (base["hours"], base["amount"]) == ("30.4", "1124.80")
    assert (leave["amount"], leave["rate"]) == ("281.20", "37")
    assert slip["gross"] == "1406.00" and slip["annual_leave_taken"] == "7.6000"


def test_leave_without_pay_reduces_a_salary(env):
    e = _salaried(env)
    run = _run(env, **WEEK)
    slip = run["payslips"][0]
    r = env.api.post(f"{API}/pay-runs/{run['id']}/payslips/{slip['id']}/lines",
                     json={"pay_item_id": _items(env)["LWOP"]["id"], "hours": "7.6"})
    slip = r.json()["payslips"][0]
    assert slip["gross"] == "1124.80"
    assert slip["annual_leave_hours"] == "2.3385"            # 30.4 h x 4/52


def test_standard_pay_fills_new_runs(env):
    e = _salaried(env)
    env.api.post(f"{API}/pay-items", json={"code": "UNION", "name": "Union fees",
                                           "kind": "deduction", "category": "deduction"})
    env.api.post(f"{API}/employees/{e['id']}/pay-items",
                 json={"pay_item_id": _items(env)["UNION"]["id"], "standard_amount": "12.50"})
    slip = _run(env, **WEEK)["payslips"][0]
    assert any(l["code"] == "UNION" and l["amount"] == "12.50" for l in slip["lines"])
    assert slip["deductions"] == "12.50"


def test_offsets_and_extra_tax_reach_the_pay_run(env):
    _employee(env, tax_offsets_annual="2600", extra_tax_per_pay="10")
    [slip] = _run(env)["payslips"]
    # fortnightly 3040: 610 - 3.8% x 2600 (99) + 10
    assert slip["payg"] == "521.00"


def test_employer_costs_are_journalled(env, verified):
    e = _employee(env)
    env.api.post(f"{API}/pay-items", json={"code": "WCOMP", "name": "Workers compensation",
                                           "kind": "expense", "category": "expense",
                                           "calc_method": "percent", "default_percent": "2",
                                           "is_ote": False})
    env.api.post(f"{API}/pay-items", json={"code": "XSUPER", "name": "Employer additional super",
                                           "kind": "super", "super_type": "employer_additional",
                                           "category": "employer_super", "is_ote": False})
    items = _items(env)
    run = _run(env)
    slip = run["payslips"][0]
    env.api.post(f"{API}/pay-runs/{run['id']}/payslips/{slip['id']}/lines",
                 json={"pay_item_id": items["WCOMP"]["id"]})
    r = env.api.post(f"{API}/pay-runs/{run['id']}/payslips/{slip['id']}/lines",
                     json={"pay_item_id": items["XSUPER"]["id"], "amount": "100"})
    slip = r.json()["payslips"][0]
    assert slip["net"] == "2430.00"                     # unchanged by employer costs
    assert (slip["employer_expenses"], slip["employer_super_extra"]) == ("60.80", "100.00")
    env.api.post(f"{API}/pay-runs/{run['id']}/finalise")
    entries = {(e["account"], e["debit"], e["credit"])
               for e in env.api.get(f"{API}/pay-runs/{run['id']}/journal").json()["entries"]}
    assert ("6120", "60.80", "0.00") in entries and ("2195", "0.00", "60.80") in entries
    assert ("6110", "464.80", "0.00") in entries and ("2160", "0.00", "464.80") in entries
    r = _post(env, run["id"])
    assert r.headers.get("HX-Redirect") == f"/payroll/pay-runs/{run['id']}", r.headers
    assert env.api.get(f"{API}/pay-runs/{run['id']}").json()["status"] == "posted"


def test_leave_balance_follows_finalised_runs_and_adjustments(env, verified):
    e = _salaried(env)
    env.api.post(f"{API}/employees/{e['id']}/leave-adjustments", json={
        "leave_type": "annual", "kind": "carry_over", "hours": "5.846", "effective_date": "2026-06-30"})
    run = _run(env, **WEEK)
    slip = run["payslips"][0]
    env.api.post(f"{API}/pay-runs/{run['id']}/payslips/{slip['id']}/lines",
                 json={"pay_item_id": _items(env)["ANNUAL_LEAVE"]["id"], "hours": "7.6"})
    env.api.post(f"{API}/pay-runs/{run['id']}/finalise")
    leave = env.api.get(f"{API}/employees/{e['id']}/leave", params={"as_of": "2026-07-31"}).json()
    annual = next(b for b in leave["balances"] if b["leave_type"] == "annual")
    # carry 5.846 ; this year: accrued 38 x 4/52 = 2.9231, taken 7.6
    assert (annual["carry_over"], annual["year_to_date"], annual["total"]) == ("5.846", "-4.677", "1.169")


def test_opening_pay_history_counts_toward_the_super_cap(env, verified):
    e = _employee(env, pay_frequency="monthly", rate_unit="annual", pay_rate="300000")
    items = _items(env)
    env.api.put(f"{API}/employees/{e['id']}/pay-history", json={
        "month": "2026-07-01", "entries": [{"pay_item_id": items["BASE_SALARY"]["id"], "amount": "270830"}]})
    run = _run(env, period="monthly", period_start="2026-08-01", period_end="2026-08-31",
               payment_date="2026-08-31")
    assert run["payslips"][0]["super_guarantee"] == "0.00"
    ytd = env.api.get(f"{API}/employees/{e['id']}/pay-history", params={"month": "2026-07-01"}).json()
    assert ytd["year_to_date"]["gross"] == "270830.00"


def test_the_api_side_never_calls_celerp_itself():
    """In Celerp's desktop app the API process is not told the API's address, so
    a call to Celerp from inside the payroll API cannot connect ("Celerp accounting
    could not be reached"). Every call to Celerp belongs on the page side."""
    import breezio_au_payroll.routes as api_module
    from pathlib import Path
    assert "api_request" not in Path(api_module.__file__).read_text()
    assert "import ledger" not in Path(api_module.__file__).read_text()


def test_the_payg_and_super_items_choose_their_accounts(env, verified):
    items = {i["code"]: i for i in env.api.get(f"{API}/pay-items").json()["items"]}
    env.api.patch(f"{API}/pay-items/{items['PAYG']['id']}", json={"liability_account": "2141"})
    env.ledger["chart"]["2141"] = {"code": "2141", "name": "PAYG Withholding Payable"}
    _employee(env)
    run = _run(env)
    env.api.post(f"{API}/pay-runs/{run['id']}/finalise")
    info = env.api.get(f"{API}/pay-runs/{run['id']}/journal").json()
    assert ("2141", "0.00", "610.00") in {(e["account"], e["debit"], e["credit"]) for e in info["entries"]}
    assert "2141" in info["required_accounts"]
    assert _post(env, run["id"]).headers.get("HX-Redirect")
