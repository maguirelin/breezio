# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""The module's only door into Celerp's general ledger.

A module outside Celerp's own cannot use the internal journal service, so every
posting goes through Celerp's public accounting API with api_request, as the
signed-in user. Keeping that in one file means a later switch (for example to
first-party module journals) changes this file and nothing else.

Every journal carries an idempotency token built from what it records (a pay
run id). Celerp answers a repeat of the same token with the same journal, so a
retry after a timeout cannot post a pay run twice.
"""
from __future__ import annotations

from decimal import Decimal

from celerp.modules.api import api_request

from breezio_au_payroll.journal import DEFAULT_ACCOUNTS, Posting


class LedgerError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _detail(r) -> str:
    try:
        body = r.json()
    except ValueError:
        return r.text[:200]
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        detail = detail.get("message") or str(detail)
    return detail if isinstance(detail, str) else str(body)[:200]


async def _call(request, method: str, path: str, *, json: dict | None = None):
    try:
        r = await api_request(request, method, path, json=json)
    except Exception as exc:  # noqa: BLE001 - unreachable is one fact to the user
        raise LedgerError(503, "Celerp accounting could not be reached. Is the accounting "
                               "module turned on?") from exc
    if r.status_code == 404:
        raise LedgerError(503, "Celerp accounting is not available. Turn on the accounting "
                               "module to post payroll.")
    return r


async def get_accounts(request) -> dict[str, dict]:
    """The company's chart, keyed by account code."""
    r = await _call(request, "GET", "/accounting/chart")
    if r.status_code != 200:
        raise LedgerError(r.status_code, _detail(r))
    return {a["code"]: a for a in r.json().get("items", [])}


async def prepare_accounts(request, codes: dict[str, str], extra: set[str]) -> None:
    """Make sure every account a journal will use exists.

    A purpose still on its default code is created when missing. A code the
    company chose itself, or one set on a pay line, must already be in the chart:
    creating it would guess at a name and type the company did not choose.
    """
    chart = await get_accounts(request)
    for purpose, code in codes.items():
        if code in chart:
            continue
        default_code, name, account_type = DEFAULT_ACCOUNTS[purpose]
        if code != default_code:
            raise LedgerError(422, f"Account {code} (set for {purpose}) is not in the chart of accounts")
        r = await _call(request, "POST", "/accounting/accounts",
                        json={"code": code, "name": name, "account_type": account_type})
        if r.status_code not in (200, 201):
            raise LedgerError(r.status_code, f"Could not create account {code}: {_detail(r)}")
    missing = sorted(code for code in extra if code not in chart)
    if missing:
        raise LedgerError(422, f"Pay lines post to accounts that are not in the chart: {', '.join(missing)}")


async def post_journal(request, *, date: str, memo: str, token: str,
                       postings: list[Posting]) -> str:
    """Post and return Celerp's journal id."""
    payload = {"ts": date, "memo": memo, "idempotency_token": token,
               "entries": [{"account": p.account, "debit": float(p.debit), "credit": float(p.credit)}
                           for p in postings if p.debit or p.credit]}
    if sum(Decimal(str(e["debit"])) - Decimal(str(e["credit"])) for e in payload["entries"]) != 0:
        raise LedgerError(422, "the journal does not balance")
    r = await _call(request, "POST", "/accounting/journal-entries", json=payload)
    if r.status_code not in (200, 201):
        raise LedgerError(r.status_code, _detail(r))
    return r.json()["je_id"]
