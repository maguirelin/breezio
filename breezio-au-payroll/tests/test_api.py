# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""The payroll API against a real SQLite database and the real router."""
from __future__ import annotations

from breezio_au_payroll.routes import valid_abn, valid_tfn

API = "/api/payroll"
VALID_TFN = "123 456 782"


def _employee(env, **body):
    body = {"first_name": "Jo", "last_name": "Citizen", "pay_frequency": "fortnightly",
            "employment_basis": "F", **body}
    r = env.api.post(f"{API}/employees", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_tfn_and_abn_checksums():
    assert valid_tfn(VALID_TFN)
    assert not valid_tfn("123456789")
    assert not valid_tfn("12345")
    assert valid_abn("51 824 753 556")
    assert not valid_abn("51824753557")


def test_tfn_is_stored_encrypted_and_never_returned(env):
    item = _employee(env, tfn=VALID_TFN)
    assert item["tfn_masked"] == "*** *** 782"
    assert item["tfn_status"] == "provided"
    assert "tfn" not in item and "tfn_cipher" not in item
    [row] = env.rows("aupay_employee", id=item["id"])
    assert row["tfn_cipher"].startswith("v1:")
    assert "123456782" not in row["tfn_cipher"]
    assert env.rows("aupay_keys", company_id=env.company_id)


def test_tfn_decrypts_back(env):
    import asyncio
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from breezio_au_payroll import vault

    item = _employee(env, tfn=VALID_TFN)
    [row] = env.rows("aupay_employee", id=item["id"])

    async def _read():
        engine = create_async_engine(str(env._engine.url).replace("sqlite:", "sqlite+aiosqlite:"))
        async with AsyncSession(engine) as session:
            value = await vault.decrypt(session, uuid.UUID(str(env.company_id)), row["tfn_cipher"])
        await engine.dispose()
        return value

    assert asyncio.run(_read()) == "123456782"


def test_an_invalid_tfn_is_refused(env):
    r = env.api.post(f"{API}/employees", json={"first_name": "A", "tfn": "123456789"})
    assert r.status_code == 422
    assert env.rows("aupay_employee") == []


def test_bank_account_is_masked(env):
    item = _employee(env, bank_bsb="062-000", bank_account="12345678")
    assert item["bank_account_masked"] == "***678"
    [row] = env.rows("aupay_employee", id=item["id"])
    assert row["bank_account_cipher"].startswith("v1:")


def test_unknown_codes_are_refused(env):
    assert env.api.post(f"{API}/employees", json={"employment_basis": "X"}).status_code == 422
    assert env.api.post(f"{API}/employees", json={"residency": "mars"}).status_code == 422


def test_another_company_cannot_see_an_employee(env):
    item = _employee(env)
    with env.as_company(env.other_company_id):
        assert env.api.get(f"{API}/employees/{item['id']}").status_code == 404
        assert env.api.get(f"{API}/employees").json()["items"] == []


def test_archive_and_restore(env):
    item = _employee(env)
    env.api.post(f"{API}/employees/{item['id']}/archive")
    assert env.api.get(f"{API}/employees").json()["items"] == []
    assert len(env.api.get(f"{API}/employees", params={"show": "archived"}).json()["items"]) == 1
    env.api.post(f"{API}/employees/{item['id']}/restore")
    assert len(env.api.get(f"{API}/employees").json()["items"]) == 1


def test_settings_validate_the_abn(env):
    assert env.api.put(f"{API}/settings", json={"abn": "51824753557"}).status_code == 422
    r = env.api.put(f"{API}/settings", json={"abn": "51 824 753 556", "payer_name": "Breezio"})
    assert r.status_code == 200 and r.json()["abn"] == "51824753556"
    assert env.api.get(f"{API}/settings").json()["configured"] is True


def test_pay_item_codes_are_unique(env):
    body = {"code": "ORD", "name": "Ordinary hours"}
    assert env.api.post(f"{API}/pay-items", json=body).status_code == 201
    assert env.api.post(f"{API}/pay-items", json=body).status_code == 409


def test_preview_gross_to_net(env):
    item = _employee(env, tfn=VALID_TFN)
    r = env.api.post(f"{API}/preview", json={
        "employee_id": item["id"], "payment_date": "2025-08-14",
        "lines": [{"amount": "2000", "hours": "76"}]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["payg"], body["net"], body["super_guarantee"]) == ("286", "1714.00", "240.00")
    assert body["table_status"] == "unverified" and body["warnings"]


def test_preview_refuses_a_year_without_coefficients(env):
    item = _employee(env, tfn=VALID_TFN, study_loan=True)   # FY2025-26 has no Schedule 8
    r = env.api.post(f"{API}/preview", json={
        "employee_id": item["id"], "payment_date": "2025-08-14", "lines": [{"amount": "2000"}]})
    assert r.status_code == 422
    assert "Schedule 8" in r.json()["detail"]


def test_a_role_without_manage_accounting_is_refused(make_env):
    env = make_env(role="operator")
    assert env.api.get(f"{API}/employees").status_code == 403
    assert env.api.post(f"{API}/employees", json={"first_name": "A"}).status_code == 403


def test_no_tfn_rate_needs_no_scale(env):
    item = _employee(env)                    # no TFN: the flat 47% needs no scale
    r = env.api.post(f"{API}/preview", json={
        "employee_id": item["id"], "payment_date": "2026-07-09", "lines": [{"amount": "2000"}]})
    assert r.status_code == 200 and r.json()["payg"] == "940"


def test_preview_uses_the_fy2026_27_coefficients(env):
    item = _employee(env, tfn=VALID_TFN)
    r = env.api.post(f"{API}/preview", json={
        "employee_id": item["id"], "payment_date": "2026-07-09", "lines": [{"amount": "2000"}]})
    assert r.status_code == 200
    assert (r.json()["payg"], r.json()["table_year"]) == ("276", "2026-27")


def test_preview_adds_the_study_loan_component(env):
    item = _employee(env, tfn=VALID_TFN, study_loan=True)
    r = env.api.post(f"{API}/preview", json={
        "employee_id": item["id"], "payment_date": "2026-07-09", "lines": [{"amount": "3000"}]})
    assert r.status_code == 200 and r.json()["payg"] == "646"   # ATO calculator: $646


def test_preview_caps_super_at_the_annual_base(env):
    item = _employee(env, tfn=VALID_TFN, pay_frequency="monthly")
    r = env.api.post(f"{API}/preview", json={
        "employee_id": item["id"], "payment_date": "2027-05-17",
        "lines": [{"category": "bonus", "amount": "100000"}], "ote_to_date": "206250"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["super_guarantee"], body["super_capped"], body["super_cap_period"]) == (
        "7749.60", True, "year")
