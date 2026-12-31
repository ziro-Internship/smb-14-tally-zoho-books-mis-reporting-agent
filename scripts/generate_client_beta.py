"""Generate the synthetic Tally exports for the Day 17 swap test client (Beta Synthetic Services LLP).

    python scripts/generate_client_beta.py

Writes two Tally Prime day-book exports (sales and receipt vouchers), one per quarter, to
data/clients/beta/. Everything is synthetic: Faker en_IN names with a fixed seed, made-up amounts,
no GSTINs. Beta is deliberately unlike the main dataset (Alpha): a services business in Karnataka
with its own ledger names, a different period (April-September 2026) and accounting-mode invoices
(sales ledgers, no stock items). It also contains, on purpose, one cancelled voucher and one voucher
with a ledger that is not in Beta's ledger_mappings, so the import checks have something to find.
"""
from __future__ import annotations

import csv
import random
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from faker import Faker

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "clients" / "beta"
SEED = 2026
START, END = date(2026, 4, 1), date(2026, 9, 30)
PAISE = Decimal("0.01")

SALES_DOMESTIC = "Consulting Fees - Domestic"
SALES_EXPORT = "Export of Services (LUT)"
SALES_AMC = "AMC Income"
CGST, SGST, IGST = "Duties - Central Tax", "Duties - State Tax", "Duties - Integrated Tax"
BANK, CASH, ROUNDING = "Current A/c - Synthetic Bank", "Petty Cash", "Rounding Off"
UNMAPPED = "Travel Expenses Recovered"   # on purpose: not in Beta's ledger_mappings


def money(x: Decimal) -> Decimal:
    return x.quantize(PAISE, rounding=ROUND_HALF_UP)


def parties(fake: Faker) -> list[tuple[str, str]]:
    """(ledger name, kind): kind is 'local' (Karnataka), 'interstate' or 'export'. Never an Alpha name."""
    alpha = set()
    alpha_file = ROOT / "data" / "customers.csv"
    if alpha_file.exists():
        with open(alpha_file, newline="", encoding="utf-8") as f:
            alpha = {row["customer_name"] for row in csv.DictReader(f)}
    names: list[str] = []
    while len(names) < 10:
        name = fake.company()
        if name not in alpha and name not in names:
            names.append(name)
    kinds = ["local"] * 5 + ["interstate"] * 3 + ["export"] * 2
    return list(zip(names, kinds))


def entry(parent: ET.Element, ledger: str, amount: Decimal, positive: bool, bill: str | None = None) -> None:
    e = ET.SubElement(parent, "ALLLEDGERENTRIES.LIST")
    ET.SubElement(e, "LEDGERNAME").text = ledger
    ET.SubElement(e, "ISDEEMEDPOSITIVE").text = "Yes" if positive else "No"
    ET.SubElement(e, "AMOUNT").text = f"{-amount if positive else amount:.2f}"
    if bill:
        b = ET.SubElement(e, "BILLALLOCATIONS.LIST")
        ET.SubElement(b, "NAME").text = bill
        ET.SubElement(b, "BILLTYPE").text = "Agst Ref"
        ET.SubElement(b, "AMOUNT").text = f"{amount:.2f}"


def voucher(parent: ET.Element, kind: str, number: str, when: date, party: str) -> ET.Element:
    msg = ET.SubElement(parent, "TALLYMESSAGE")
    v = ET.SubElement(msg, "VOUCHER", VCHTYPE=kind, ACTION="Create")
    ET.SubElement(v, "DATE").text = when.strftime("%Y%m%d")
    ET.SubElement(v, "VOUCHERTYPENAME").text = kind
    ET.SubElement(v, "VOUCHERNUMBER").text = number
    ET.SubElement(v, "PARTYLEDGERNAME").text = party
    return v


def build() -> dict[str, ET.Element]:
    fake = Faker("en_IN")
    Faker.seed(SEED)
    rng = random.Random(SEED)
    customers = parties(fake)

    files: dict[str, ET.Element] = {}
    bodies: dict[str, ET.Element] = {}
    for label in ("2026-27_Q1", "2026-27_Q2"):
        env = ET.Element("ENVELOPE")
        header = ET.SubElement(env, "HEADER")
        ET.SubElement(header, "TALLYREQUEST").text = "Import Data"
        bodies[label] = ET.SubElement(ET.SubElement(ET.SubElement(env, "BODY"), "IMPORTDATA"), "REQUESTDATA")
        files[label] = env

    days = (END - START).days
    dates = sorted(START + timedelta(days=rng.randrange(days + 1)) for _ in range(72))
    receipts: list[tuple[date, str, str, Decimal]] = []
    for n, when in enumerate(dates, 1):
        party, kind = customers[rng.randrange(len(customers))]
        number = f"BSS/26-27/{n:04d}"
        body = bodies["2026-27_Q1" if when.month <= 6 else "2026-27_Q2"]
        ledger = SALES_EXPORT if kind == "export" else (SALES_AMC if rng.random() < 0.3 else SALES_DOMESTIC)
        base = money(Decimal(rng.randrange(2_500_000, 35_000_000)) / 100)
        cgst = sgst = igst = Decimal("0.00")
        if kind == "local":
            cgst = sgst = money(base * Decimal("0.09"))
        elif kind == "interstate":
            igst = money(base * Decimal("0.18"))
        extra = money(Decimal(rng.randrange(150_000, 900_000)) / 100) if n == 17 else Decimal("0.00")
        exact = base + cgst + sgst + igst + extra
        total = exact.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        rounding = total - exact

        v = voucher(body, "Sales", number, when, party)
        if n == 40:
            ET.SubElement(v, "ISCANCELLED").text = "Yes"
        entry(v, party, total, positive=True, bill=number)
        entry(v, ledger, base, positive=False)
        for name, amount in ((CGST, cgst), (SGST, sgst), (IGST, igst), (UNMAPPED, extra)):
            if amount:
                entry(v, name, amount, positive=False)
        if rounding:
            entry(v, ROUNDING, abs(rounding), positive=rounding < 0)

        if n != 40 and rng.random() < 0.7:
            paid_on = when + timedelta(days=rng.randrange(7, 60))
            if paid_on <= END:
                amount = total if rng.random() < 0.85 else money(total * Decimal("0.5"))
                receipts.append((paid_on, party, number, amount))

    for n, (when, party, bill, amount) in enumerate(sorted(receipts), 1):
        body = bodies["2026-27_Q1" if when.month <= 6 else "2026-27_Q2"]
        v = voucher(body, "Receipt", f"BSS/RCT/{n:04d}", when, party)
        entry(v, party, amount, positive=False, bill=bill)
        entry(v, CASH if amount < 40_000 else BANK, amount, positive=True)
    return files


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for label, env in build().items():
        ET.indent(env)
        path = OUT / f"daybook_{label}.xml"
        path.write_bytes(ET.tostring(env, encoding="utf-8", xml_declaration=True))
        print(f"wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
