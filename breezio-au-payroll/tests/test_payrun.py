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
    line_id = next(l["id"] for l in slip["lines"] if l["code"] == "ORD")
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
    r = env.api.post(f"{API}/pay-runs/{run['id']}/post")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "posted" and r.json()["journal_id"] == "je:1"
    assert sorted(env.ledger["created"]) == ["2160", "2170", "2190", "6100", "6110"]
    assert env.api.post(f"{API}/pay-runs/{run['id']}/post").json()["journal_id"] == "je:1"
    assert len(env.ledger["journals"]) == 1
    assert env.api.post(f"{API}/pay-runs/{run['id']}/mark-paid").json()["status"] == "paid"


def test_posting_needs_a_finalised_run(env):
    _employee(env)
    run = _run(env)
    assert env.api.post(f"{API}/pay-runs/{run['id']}/post").status_code == 409
    assert env.ledger["journals"] == {}


def test_posting_says_so_when_accounting_is_unreachable(env, verified):
    _employee(env)
    run = _run(env)
    env.api.post(f"{API}/pay-runs/{run['id']}/finalise")
    env.inject["/accounting"] = "raise"
    r = env.api.post(f"{API}/pay-runs/{run['id']}/post")
    assert r.status_code == 503 and "accounting" in r.json()["detail"]
    assert env.api.get(f"{API}/pay-runs/{run['id']}").json()["status"] == "finalised"


def test_a_custom_account_must_already_exist(env, verified):
    env.api.put(f"{API}/settings", json={"gl_accounts": {"wages": "6999"}})
    _employee(env)
    run = _run(env)
    env.api.post(f"{API}/pay-runs/{run['id']}/finalise")
    r = env.api.post(f"{API}/pay-runs/{run['id']}/post")
    assert r.status_code == 422 and "6999" in r.json()["detail"]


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
