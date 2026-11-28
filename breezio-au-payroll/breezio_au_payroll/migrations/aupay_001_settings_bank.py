# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""0.2.0: the payer's bank details for the ABA file, on aupay_settings.

aupay_settings shipped in 0.1.0, and create_all cannot add columns to a table
that exists, so they are added here. On a fresh install the table does not
exist yet when migrations run (create_all makes it, already with the columns),
so this step does nothing then. Each column is checked first, so running again
is harmless.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

COLUMNS = {
    "aba_bank_code": 3, "aba_user_name": 26, "aba_user_id": 6,
    "aba_bsb": 7, "aba_account_number": 9, "aba_account_name": 32,
}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "aupay_settings" not in inspector.get_table_names():
        return
    existing = {c["name"] for c in inspector.get_columns("aupay_settings")}
    for name, length in COLUMNS.items():
        if name not in existing:
            op.add_column("aupay_settings", sa.Column(name, sa.String(length), nullable=False,
                                                      server_default=""))
