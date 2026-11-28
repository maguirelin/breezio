# Breezio AU Payroll (`breezio-au-payroll`)

Australian payroll for Celerp, version 0.3.0:

- employees, with a page per area like a desktop payroll package: employment
  details, salary and wages, leave, deductions, superannuation, expenses,
  taxes, payment details, standard pay and pay history;
- pay items: base salary or hourly pay, overtime, paid leave, leave without
  pay, bonuses, deductions, salary sacrifice, employer additional super and
  employer expenses, fixed or as a percentage, allocated per employee with a
  standard amount (the employee's standard pay);
- pay runs: draft, recalculated on every change, then finalised and locked;
- the pay calculation: PAYG withholding (NAT 1004 Schedules 1 and 8), tax
  offsets, withholding variations and extra tax, superannuation guarantee with
  the maximum contribution base (including opening pay history) and the
  under-18 rule, NES leave accrual, and leave balances;
- the general ledger journal for each run, posted through Celerp's accounting API;
- payslip PDFs with year-to-date totals and leave balances, and the ABA bank file.

STP Phase 2 lodgment ships separately as `breezio-au-stp`, and BAS as
`breezio-au-bas`. Both lodge through the Breezio Lodgment Hub.

Proprietary: see `LICENSE`. This repository is built from
[`celerp/celerp-module-template`](https://github.com/celerp/celerp-module-template).
`AGENTS.md` holds the template's rules, and `TEMPLATE_README.md` keeps its
developer guide.

## Data access

- **Reads and writes its own tables** (`aupay_settings`, `aupay_employee`,
  `aupay_pay_item`, `aupay_pay_run`,
  `aupay_payslip`, `aupay_payslip_line`, `aupay_employee_pay_item`,
  `aupay_leave_adjustment`, `aupay_pay_history`, `aupay_keys`), always scoped to the signed-in company.
- **Holds personal and tax information:** names, dates of birth, addresses, tax
  file numbers, bank details, pay rates and super fund details.
  - Tax file numbers and bank account numbers are encrypted with AES-256-GCM
    before they are stored. They are never returned by the API; only their last
    three digits are.
  - The installation key lives in Celerp's data directory
    (`breezio-au-payroll/installation.key`, mode 0600).
- **Reads the company's chart of accounts, creates the payroll accounts it
  needs** (6100 Wages, 6110 Super expense, 6120 Payroll expenses, 2160 Super
  payable, 2170 Net wages payable, 2190 Payroll deductions payable, 2195
  Employer payroll expenses payable; 2130 PAYG is reused), only those a journal uses, **and posts one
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
