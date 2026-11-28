# Breezio AU Payroll (`breezio-au-payroll`)

Australian payroll for Celerp: employees, pay items, and the pay calculation
(PAYG withholding under NAT 1004 Schedule 1, superannuation guarantee, and NES
leave accrual). Pay runs, payslips, the ABA bank file and GL posting are next.
STP Phase 2 lodgment ships separately as `breezio-au-stp`, and BAS as
`breezio-au-bas`. Both lodge through the Breezio Lodgment Hub.

Proprietary: see `LICENSE`. This repository is built from
[`celerp/celerp-module-template`](https://github.com/celerp/celerp-module-template).
`AGENTS.md` holds the template's rules, and `TEMPLATE_README.md` keeps its
developer guide.

## Data access

- **Reads and writes its own tables** (`aupay_settings`, `aupay_employee`,
  `aupay_pay_item`, `aupay_keys`), always scoped to the signed-in company.
- **Holds personal and tax information:** names, dates of birth, addresses, tax
  file numbers, bank details, pay rates and super fund details.
  - Tax file numbers and bank account numbers are encrypted with AES-256-GCM
    before they are stored. They are never returned by the API; only their last
    three digits are.
  - The installation key lives in Celerp's data directory
    (`breezio-au-payroll/installation.key`, mode 0600).
- **Reads the company's chart of accounts and posts journal entries** through
  Celerp's accounting API (from the pay run step on).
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
| FY2026-27 | unverified | Scales 1 to 6, Schedule 8 and the $270,830 annual contribution base entered from the ATO; still needs golden cases |

## Slots

A module may fill these slots: `nav`, `search_provider`, `bulk_action`,
`item_action`, `pricing_action`, `doc_detail_actions`, `doc_detail_badges`,
`category_schema`, `send_to_targets`, `catalog_channel`, `projection_handler`,
`on_company_created`, `on_modules_ready`, `doc_finalize_hook`, `on_doc_payment`,
`item_lineage_guard`, `fixed_asset_rules`, `label_source`, `import_target`. This module
fills `nav` only.

## Checks

```
python lint.py breezio-au-payroll
pytest tests -n auto --ignore=tests/test_core_parity.py
PYTHONPATH=<celerp checkout>:breezio-au-payroll pytest breezio-au-payroll/tests -n auto
```
