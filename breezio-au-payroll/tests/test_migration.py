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
