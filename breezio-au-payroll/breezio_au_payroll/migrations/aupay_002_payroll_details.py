# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""0.3.0: employment, tax and pay item details, and leave/pay-run columns.

Adds columns to tables shipped in 0.1.0/0.2.0. The new tables
(aupay_employee_pay_item, aupay_leave_adjustment, aupay_pay_history) come from
models.py through create_all. Each column is checked first and a table that
does not exist yet (a fresh install) is skipped, so running again is harmless.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

S = sa.String
N = sa.Numeric
COLUMNS = {
    "aupay_employee": [
        ("gender", S(1), ""), ("employment_category", S(10), "permanent"),
        ("payslip_delivery", S(10), "email"), ("payslip_email", S(200), ""),
        ("wage_gl_account", S(30), ""), ("withholding_variation_rate", N(6, 2), None),
        ("tax_offsets_annual", N(12, 2), "0"), ("extra_tax_per_pay", N(12, 2), "0"),
    ],
    "aupay_pay_item": [
        ("kind", S(12), "wage"), ("wage_basis", S(8), "hourly"), ("rate_multiplier", N(6, 4), "1"),
        ("leave_type", S(12), ""), ("super_type", S(20), ""), ("calc_method", S(10), "fixed"),
        ("default_amount", N(14, 2), "0"), ("default_percent", N(7, 4), "0"),
        ("liability_account", S(30), ""),
    ],
    "aupay_payslip": [
        ("employer_super_extra", N(14, 2), "0"), ("employer_expenses", N(14, 2), "0"),
        ("annual_leave_taken", N(10, 4), "0"), ("personal_leave_taken", N(10, 4), "0"),
    ],
    "aupay_payslip_line": [
        ("pay_item_id", sa.Uuid(as_uuid=True), None), ("kind", S(12), "wage"),
        ("leave_type", S(12), ""), ("super_type", S(20), ""), ("percent", N(7, 4), "0"),
        ("liability_account", S(30), ""), ("auto", sa.Boolean(), sa.false()),
    ],
}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table, columns in COLUMNS.items():
        if table not in tables:
            continue
        existing = {c["name"] for c in inspector.get_columns(table)}
        for name, type_, default in columns:
            if name in existing:
                continue
            if default is None:
                op.add_column(table, sa.Column(name, type_, nullable=True))
            else:
                op.add_column(table, sa.Column(name, type_, nullable=False, server_default=default))
