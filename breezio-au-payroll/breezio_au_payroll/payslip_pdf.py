# SPDX-License-Identifier: LicenseRef-Breezio-Proprietary
"""The payslip PDF, with what the Fair Work Regulations (reg 3.46) require:
employer name and ABN, employee name, pay period and payment date, gross and
net pay, each deduction, hours and the ordinary hourly rate, super paid and the
fund it goes to. Built from the finalised payslip's snapshot, so it reads the
same however the employee's record changes later. Uses reportlab, which Celerp
ships.
"""
from __future__ import annotations

import io
from decimal import Decimal
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

CATEGORY_LABELS = {"deduction": "Deduction", "salary_sacrifice_super": "Salary sacrifice (super)",
                   "salary_sacrifice_other": "Salary sacrifice"}


def _money(value) -> str:
    return f"${Decimal(value or 0):,.2f}"


def _grid(rows, widths) -> Table:
    t = Table(rows, colWidths=widths, hAlign="LEFT")
    t.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.grey),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return t


def render(*, payer: dict, run: dict, slip: dict, lines: list[dict], ytd: dict | None = None,
           leave_balances: dict | None = None) -> bytes:
    styles = getSampleStyleSheet()
    snap = slip["snapshot"]
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=f"Payslip {snap['name']} {run['payment_date']}")
    story = [
        Paragraph(f"<b>{escape(payer.get('payer_name') or 'Employer')}</b>", styles["Title"]),
        Paragraph(f"ABN {escape(payer.get('abn') or '(not set)')}", styles["Normal"]),
        Spacer(1, 6 * mm),
        _grid([["Payslip", ""],
               ["Employee", snap["name"]],
               ["Pay period", f"{run['period_start']} to {run['period_end']} ({run['period']})"],
               ["Payment date", run["payment_date"]],
               ["Classification", snap.get("classification") or "-"]], [55 * mm, 110 * mm]),
        Spacer(1, 5 * mm),
    ]
    lines = [l for l in lines if l.get("kind", "wage") != "expense"]   # the employer's own costs
    earnings = [l for l in lines if l["category"] not in CATEGORY_LABELS
                and l.get("kind", "wage") in ("wage", "")]
    rows = [["Earnings", "Hours", "Rate", "Amount"]]
    rows += [[l["name"] or l["code"], f"{Decimal(l['hours'] or 0):.2f}" if Decimal(l["hours"] or 0) else "",
              _money(l["rate"]) if Decimal(l["rate"] or 0) else "", _money(l["amount"])] for l in earnings]
    rows.append(["Gross pay", "", "", _money(slip["gross"])])
    story += [_grid(rows, [75 * mm, 25 * mm, 30 * mm, 35 * mm]), Spacer(1, 5 * mm)]

    rows = [["Deductions", "", "", "Amount"], ["PAYG tax withheld", "", "", _money(slip["payg"])]]
    rows += [[f"{CATEGORY_LABELS[l['category']]}: {l['name'] or l['code']}", "", "", _money(l["amount"])]
             for l in lines if l["category"] in CATEGORY_LABELS
             or l.get("kind") == "deduction" and l["category"] not in CATEGORY_LABELS]
    rows.append(["Net pay", "", "", _money(slip["net"])])
    story += [_grid(rows, [75 * mm, 25 * mm, 30 * mm, 35 * mm]), Spacer(1, 5 * mm)]

    fund = snap.get("super_fund_usi") or "(fund not set)"
    member = snap.get("super_member_number")
    story += [_grid([
        ["Superannuation", "", "", "Amount"],
        [f"Super guarantee to fund {fund}" + (f", member {member}" if member else ""), "", "",
         _money(slip["super_guarantee"])],
        *([["Employer additional super", "", "", _money(slip["employer_super_extra"])]]
          if Decimal(slip.get("employer_super_extra") or 0) else []),
    ], [75 * mm, 25 * mm, 30 * mm, 35 * mm]), Spacer(1, 5 * mm)]
    if ytd:
        story += [_grid([["Year to date", "", "", "Amount"],
                         ["Gross pay", "", "", _money(ytd.get("gross"))],
                         ["PAYG tax withheld", "", "", _money(ytd.get("payg"))],
                         ["Super guarantee", "", "", _money(ytd.get("super_guarantee"))]],
                        [75 * mm, 25 * mm, 30 * mm, 35 * mm]), Spacer(1, 5 * mm)]

    account = snap.get("bank_account_last3")
    story += [_grid([
        ["Paid to", ""],
        ["Account", f"BSB {snap.get('bank_bsb') or '-'}, account ending {account}" if account else "-"],
        ["Leave accrued this pay", f"Annual {Decimal(slip['annual_leave_hours'] or 0):.2f} h, "
                                   f"personal {Decimal(slip['personal_leave_hours'] or 0):.2f} h"],
        *([["Leave balance", f"Annual {Decimal(leave_balances.get('annual') or 0):.2f} h, "
                             f"personal {Decimal(leave_balances.get('personal') or 0):.2f} h"]]
          if leave_balances else []),
    ], [55 * mm, 110 * mm])]
    doc.build(story)
    return buf.getvalue()
