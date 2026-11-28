# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""The ABA (Cemtext / Direct Entry) file Australian banks import to pay wages.

Fixed-width, 120 characters per record, CRLF line endings:

- type 0, the descriptive record: the payer's bank, user name, APCA user id,
  description and processing date;
- one type 1 detail record per employee: credit (transaction code 53, "pay")
  to their BSB and account;
- optionally one balancing type 1 debit (code 13) to the payer's own account,
  which some banks require and others reject;
- type 7, the file total.

Amounts are in cents. Pure: no I/O.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

PAY = "53"
DEBIT = "13"


class AbaError(ValueError):
    pass


@dataclass(frozen=True)
class Payer:
    bank_code: str        # 3-letter financial institution abbreviation, e.g. CBA
    user_name: str        # name the bank knows the payer by
    user_id: str          # APCA user id, 6 digits
    bsb: str
    account_number: str
    account_name: str


@dataclass(frozen=True)
class Payment:
    bsb: str
    account_number: str
    account_name: str
    amount: Decimal
    reference: str


def _text(value: str, width: int) -> str:
    clean = re.sub(r"[^A-Za-z0-9 &'()*+,\-./]", " ", value or "").upper()
    return clean[:width].ljust(width)


def _bsb(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) != 6:
        raise AbaError(f"BSB {value!r} is not 6 digits")
    return f"{digits[:3]}-{digits[3:]}"


def _account(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if not 1 <= len(digits) <= 9:
        raise AbaError("an account number must be 1 to 9 digits")
    return digits.rjust(9)


def _cents(amount: Decimal, width: int) -> str:
    cents = int((Decimal(amount) * 100).to_integral_value())
    if cents < 0 or len(str(cents)) > width:
        raise AbaError(f"amount {amount} does not fit the ABA file")
    return str(cents).zfill(width)


def _detail(p: Payment, code: str, payer: Payer) -> str:
    record = ("1" + _bsb(p.bsb) + _account(p.account_number) + " " + code
              + _cents(p.amount, 10) + _text(p.account_name, 32) + _text(p.reference, 18)
              + _bsb(payer.bsb) + _account(payer.account_number) + _text(payer.user_name, 16)
              + "00000000")
    assert len(record) == 120, len(record)
    return record


def build(payer: Payer, payments: list[Payment], processing_date: date, *,
          description: str = "PAYROLL", balance: bool = False) -> str:
    if not payer.bank_code or not re.fullmatch(r"[A-Za-z]{3}", payer.bank_code):
        raise AbaError("set the payer's 3-letter bank code (for example CBA) in payroll settings")
    if not re.fullmatch(r"\d{6}", payer.user_id or ""):
        raise AbaError("set the payer's 6-digit APCA user id in payroll settings")
    payments = [p for p in payments if p.amount > 0]
    if not payments:
        raise AbaError("there are no payments to put in the file")
    header = ("0" + " " * 17 + "01" + _text(payer.bank_code, 3) + " " * 7
              + _text(payer.user_name, 26) + payer.user_id + _text(description, 12)
              + processing_date.strftime("%d%m%y") + " " * 40)
    details = [_detail(p, PAY, payer) for p in payments]
    credit = sum((p.amount for p in payments), Decimal("0"))
    debit = Decimal("0")
    if balance:
        debit = credit
        details.append(_detail(Payment(payer.bsb, payer.account_number, payer.account_name,
                                       credit, description), DEBIT, payer))
    net = abs(credit - debit)
    trailer = ("7" + "999-999" + " " * 12 + _cents(net, 10) + _cents(credit, 10)
               + _cents(debit, 10) + " " * 24 + str(len(details)).zfill(6) + " " * 40)
    for record in (header, trailer):
        assert len(record) == 120, len(record)
    return "\r\n".join([header, *details, trailer]) + "\r\n"
