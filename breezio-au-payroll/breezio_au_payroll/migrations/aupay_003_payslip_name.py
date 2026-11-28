# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""0.3.0: a payslip name on each pay item ("Name for pay slip").

Checked before it acts, and skipped on a fresh install where create_all makes
the table with the column already.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "aupay_pay_item" not in inspector.get_table_names():
        return
    if "payslip_name" not in {c["name"] for c in inspector.get_columns("aupay_pay_item")}:
        op.add_column("aupay_pay_item", sa.Column("payslip_name", sa.String(200), nullable=False,
                                                  server_default=""))
