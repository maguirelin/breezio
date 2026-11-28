# Breezio AU Payroll (`breezio-au-payroll`)

Australian payroll for Celerp, version 0.2.0:

- employees and pay items;
- pay runs: draft, recalculated on every change, then finalised and locked;
- the pay calculation: PAYG withholding (NAT 1004 Schedules 1 and 8),
  superannuation guarantee with the maximum contribution base, NES leave
  accrual, salary sacrifice and deductions;
- the general ledger journal for each run, posted through Celerp's accounting API;
- payslip PDFs and the ABA bank file for net pay.

STP Phase 2 lodgment ships separately as `breezio-au-stp`, and BAS as
`breezio-au-bas`. Both lodge through the Breezio Lodgment Hub.

Proprietary: see `LICENSE`. This repository is built from
[`celerp/celerp-module-template`](https://github.com/celerp/celerp-module-template).
`AGENTS.md` holds the template's rules, and `TEMPLATE_README.md` keeps its
developer guide.

## Data access

- **Reads and writes its own tables** (`aupay_settings`, `aupay_employee`,
  `aupay_pay_item`, `aupay_pay_run`,
  `aupay_payslip`, `aupay_payslip_line`, `aupay_keys`), always scoped to the signed-in company.
- **Holds personal and tax information:** names, dates of birth, addresses, tax
  file numbers, bank details, pay rates and super fund details.
  - Tax file numbers and bank account numbers are encrypted with AES-256-GCM
    before they are stored. They are never returned by the API; only their last
    three digits are.
  - The installation key lives in Celerp's data directory
    (`breezio-au-payroll/installation.key`, mode 0600).
- **Reads the company's chart of accounts, creates the payroll accounts it
  needs** (6100 Wages, 6110 Super expense, 2160 Super payable, 2170 Net wages
  payable, 2190 Payroll deductions payable; 2130 PAYG is reused), **and posts one
  journal per pay run** through Celerp's accounting API. Each journal has a
  fixed idempotency token, so posting again never makes a second journal.
- **Writes payslip PDFs and ABA bank files** when asked. The ABA file holds
  employees' decrypted account numbers; it is generated on request and never
  stored.
- **Requires `manage_accounting`** for every page and API route.

## Network calls

None. The module reaches Celerp only through `celerp.modules.api.api_request`.

## Tax tables

The tables are in `breezio-au-payroll/breezio_au_payroll/calc/resources/tables/`.
Each file has a `status`. Pay runs refuse any table that is not `verified`;
previews may use one, and they warn when they do.

| File | Status | To do before it can pay anyone |
|---|---|---|
| FY2024-25 | unverified | Check every coefficient against the ATO's NAT 1004 Schedule 1 |
| FY2025-26 | unverified | Same, plus the Schedule 8 study loan component (study loans are refused until then) |
| FY2026-27 | **verified** | Scales 1 to 6, Schedule 8 and the $270,830 annual contribution base, checked against 30 ATO calculator cases on 29 Nov 2026 |

## Slots

A module may fill these slots: `nav`, `search_provider`, `bulk_action`,
`item_action`, `pricing_action`, `doc_detail_actions`, `doc_detail_badges`,
`category_schema`, `send_to_targets`, `catalog_channel`, `projection_handler`,
`on_company_created`, `on_modules_ready`, `doc_finalize_hook`, `on_doc_payment`,
`item_lineage_guard`, `fixed_asset_rules`, `label_source`, `import_target`. This module
fills `nav` only (Employees and Pay runs).

## Checks

```
python lint.py breezio-au-payroll
pytest tests -n auto --ignore=tests/test_core_parity.py
PYTHONPATH=<celerp checkout>:breezio-au-payroll pytest breezio-au-payroll/tests -n auto
```
