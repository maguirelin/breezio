# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""The 0.2.0 settings migration: it adds the ABA columns to a 0.1.0 table, does
nothing on a fresh install, and is harmless to run again (Celerp runs every
migration at every start)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

MIGRATION = (Path(__file__).resolve().parents[1] / "breezio_au_payroll" / "migrations"
             / "aupay_001_settings_bank.py")


def _upgrade(engine) -> None:
    spec = importlib.util.spec_from_file_location("aupay_001", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with engine.begin() as conn:
        ops = Operations(MigrationContext.configure(conn))
        module.op = ops
        module.upgrade()


def _columns(engine) -> set[str]:
    return {c["name"] for c in sa.inspect(engine).get_columns("aupay_settings")}


def test_adds_the_bank_columns_to_a_0_1_0_table_and_keeps_rows(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE aupay_settings (id VARCHAR(36) PRIMARY KEY, "
                             "company_id VARCHAR(36), payer_name VARCHAR(200) DEFAULT '')"))
        conn.execute(sa.text("INSERT INTO aupay_settings VALUES ('1', 'c', 'Breezio')"))
    _upgrade(engine)
    _upgrade(engine)   # a second start changes nothing
    assert {"aba_bank_code", "aba_user_id", "aba_bsb", "aba_account_number"} <= _columns(engine)
    with engine.begin() as conn:
        row = conn.execute(sa.text("SELECT payer_name, aba_bsb FROM aupay_settings")).one()
    assert tuple(row) == ("Breezio", "")


def test_does_nothing_before_the_table_exists(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    _upgrade(engine)
    assert "aupay_settings" not in sa.inspect(engine).get_table_names()


MIGRATION_2 = MIGRATION.with_name("aupay_002_payroll_details.py")


def _upgrade_2(engine) -> None:
    spec = importlib.util.spec_from_file_location("aupay_002", MIGRATION_2)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with engine.begin() as conn:
        module.op = Operations(MigrationContext.configure(conn))
        module.upgrade()


def test_0_3_0_adds_columns_to_shipped_tables_and_keeps_rows(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm2.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE aupay_employee (id VARCHAR(36) PRIMARY KEY, first_name VARCHAR(100))"))
        conn.execute(sa.text("CREATE TABLE aupay_payslip_line (id VARCHAR(36) PRIMARY KEY, code VARCHAR(30))"))
        conn.execute(sa.text("INSERT INTO aupay_employee VALUES ('1', 'Jo')"))
    _upgrade_2(engine)
    _upgrade_2(engine)   # a second start changes nothing
    cols = {c["name"] for c in sa.inspect(engine).get_columns("aupay_employee")}
    assert {"gender", "tax_offsets_annual", "withholding_variation_rate"} <= cols
    line_cols = {c["name"] for c in sa.inspect(engine).get_columns("aupay_payslip_line")}
    assert {"kind", "percent", "auto"} <= line_cols
    with engine.begin() as conn:
        row = conn.execute(sa.text("SELECT first_name, employment_category FROM aupay_employee")).one()
    assert tuple(row) == ("Jo", "permanent")


def test_0_3_0_adds_the_payslip_name_column(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "aupay_003", MIGRATION.with_name("aupay_003_payslip_name.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm3.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE aupay_pay_item (id VARCHAR(36) PRIMARY KEY, name VARCHAR(200))"))
    for _ in range(2):   # a second start changes nothing
        with engine.begin() as conn:
            module.op = Operations(MigrationContext.configure(conn))
            module.upgrade()
    assert "payslip_name" in {c["name"] for c in sa.inspect(engine).get_columns("aupay_pay_item")}
