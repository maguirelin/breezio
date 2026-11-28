# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""breezio-au-payroll - Australian payroll for Celerp.

Employees, pay items and the Australian pay calculation: PAYG withholding
(NAT 1004 Schedule 1), the study and training support loan component
(Schedule 8), superannuation guarantee, and leave accrual. Pay runs, payslips,
the ABA bank file and the GL journal come next; STP Phase 2 lodgment lives in
the separate breezio-au-stp module, and BAS in breezio-au-bas.

This module makes no network calls of its own. It reaches Celerp only through
celerp.modules.api.api_request.
"""

PLUGIN_MANIFEST = {
    # ── Identity ──────────────────────────────────────────────────────────────
    "name": "breezio-au-payroll",
    "version": "0.3.1",
    "display_name": "AU Payroll",
    "description": "Australian payroll: employees, PAYG withholding, super and leave.",
    "license": "LicenseRef-Breezio-Proprietary",
    "author": "Breezio",
    "min_celerp_version": "2.5.4",

    # ── Routes ────────────────────────────────────────────────────────────────
    "api_routes": "breezio_au_payroll.routes",
    "ui_routes": "breezio_au_payroll.ui_routes",

    # ── Extension slots ───────────────────────────────────────────────────────
    # Payroll holds tax file numbers and pay rates, so every page and API route
    # is gated by manage_accounting (manager and above by default). The
    # permission registry is closed, so a dedicated payroll key is not possible.
    "slots": {
        "nav": [{
            "group": "Payroll",
            "key": "payroll_employees",
            "label": "Employees",
            "href": "/payroll",
            "order": 40,
            "permission": "manage_accounting",
        }, {
            "group": "Payroll",
            "key": "payroll_runs",
            "label": "Pay runs",
            "href": "/payroll/pay-runs",
            "order": 41,
            "permission": "manage_accounting",
        }, {
            "group": "Payroll",
            "key": "payroll_items",
            "label": "Pay items",
            "href": "/payroll/pay-items",
            "order": 42,
            "permission": "manage_accounting",
        }],
    },

    # ── Tables ────────────────────────────────────────────────────────────────
    # New tables come from models.py through create_all. A change to a table
    # already shipped will be a file in migrations/.
    "table_prefix": "aupay_",
    "migrations": "breezio_au_payroll.migrations",
    # aupay_keys holds this company's data key, wrapped by a key that never leaves
    # this installation. It is excluded from company backups: a restored company
    # elsewhere keeps its employees, but their encrypted TFNs and bank account
    # numbers need re-entering (see vault.py).
    "company_backup": {
        "aupay_settings": "include",
        "aupay_employee": "include",
        "aupay_pay_item": "include",
        "aupay_pay_run": "include",
        "aupay_payslip": "include",
        "aupay_payslip_line": "include",
        "aupay_employee_pay_item": "include",
        "aupay_leave_adjustment": "include",
        "aupay_pay_history": "include",
        "aupay_keys": "exclude",
    },

    # Help pages ship in breezio_au_payroll/help, but the manifest does not
    # declare them yet: the Community catalog's listing check runs the template
    # lint pinned at b69e0fa, which refuses the "help" key as unknown. Add back
    # "help": {"dir": "breezio_au_payroll/help"} once the catalog's pin moves on.

    # No depends_on: the module reaches accounting only through its API
    # (ledger.py), so payroll still loads when accounting is off, and posting a
    # pay run says plainly that accounting is not available instead of the whole
    # module refusing to start.
}
