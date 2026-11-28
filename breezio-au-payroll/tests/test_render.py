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


def test_create_blank_adds_an_employee(env):
    r = env.post("/payroll/create-blank")
    assert r.headers.get("HX-Redirect") == "/payroll"
    assert len(env.rows("aupay_employee")) == 1


def test_fragment_route_redirects_a_direct_load(env):
    r = env.client.get("/payroll/content", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/payroll"
