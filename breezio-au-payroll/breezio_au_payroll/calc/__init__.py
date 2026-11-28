# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""The Australian pay calculation, as pure functions over Decimal.

Nothing here touches the database, the network or Celerp. Every rate comes
from a versioned tax table (tables.py), chosen by the payment date, so a pay
run is always calculated with the table in force on the day it is paid.
"""
