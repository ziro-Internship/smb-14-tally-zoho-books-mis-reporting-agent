"""Parse a Tally Prime XML export (vouchers) into the agent's tables, defensively (Day 13).

Handles messy exports without crashing:
- an empty export or no vouchers -> empty tables, no error;
- a voucher with a missing tag (date, number, party, amount) or an invalid date -> skipped, with the
  reason listed in "skipped";
- cancelled vouchers -> status "Cancelled", optional (memo) vouchers -> "Draft", so compute_kpis leaves
  them out;
- malformed XML, DOCTYPE/ENTITY declarations (XML bomb / external entity tricks) or an oversized file
  -> TallyImportError with a plain message.

Tally keeps the party's amount negative (debit) on a sales voucher; amounts are stored as positive
values here. A sales voucher has no cost of goods, so cost_amount is None (gross margin is then "not
available" until stock costs are imported), never 0.

Day 17: each client names its ledgers differently, so `ledgers` (from ledger_mappings in the client
profile) says which ledgers are sales, CGST/SGST/IGST, cash and bank:
- a sales voucher without stock items takes its sales from the mapped sales ledgers; one with none of
  them is skipped with the reason (the mapping is probably incomplete);
- GST is read from the mapped GST ledgers (without a mapping: any ledger whose name contains CGST etc.);
- any other ledger on a voucher is listed in "warnings" and not counted, unless it is in ignore_ledgers;
- a receipt's money ledger sets account_type to Cash or Bank.
"""
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_BYTES = 20 * 1024 * 1024
SALES_TYPES = {"sales"}
RECEIPT_TYPES = {"receipt"}


class TallyImportError(ValueError):
    """The export can't be read at all. The message is safe to show."""


def _text(node: ET.Element | None, tag: str) -> str | None:
    if node is None:
        return None
    found = node.find(tag)
    if found is None or found.text is None or not found.text.strip():
        return None
    return found.text.strip()


def _date(value: str | None) -> str | None:
    """Tally dates are YYYYMMDD. Returns YYYY-MM-DD, or None if missing or not a real date."""
    if not value or not re.fullmatch(r"\d{8}", value):
        return None
    try:
        return datetime.strptime(value, "%Y%m%d").date().isoformat()
    except ValueError:
        return None


def _amount(value: str | None) -> Decimal | None:
    """'-47200.00' -> Decimal('47200.00'). Tally may add a currency symbol or commas."""
    if value is None:
        return None
    cleaned = re.sub(r"[^\d.\-]", "", value)
    try:
        return abs(Decimal(cleaned)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def _ledger_entries(voucher: ET.Element) -> list[ET.Element]:
    return voucher.findall("ALLLEDGERENTRIES.LIST") + voucher.findall("LEDGERENTRIES.LIST")


def _gst(voucher: ET.Element, kind: str, names: set[str] | None = None) -> Decimal:
    """Sum of the voucher's CGST / SGST / IGST ledger amounts. With names (the client's mapped GST
    ledgers), only those exact ledgers count; without, any ledger whose name contains the kind."""
    total = Decimal("0.00")
    for entry in _ledger_entries(voucher):
        name = (_text(entry, "LEDGERNAME") or "").strip()
        if (name.lower() in names) if names else (kind in name.upper()):
            total += _amount(_text(entry, "AMOUNT")) or Decimal("0.00")
    return total


def _names(ledgers: dict[str, Any], key: str) -> set[str]:
    return {str(n).strip().lower() for n in (ledgers.get(key) or []) if str(n).strip()}


def _status(voucher: ET.Element, default: str) -> str:
    if (_text(voucher, "ISCANCELLED") or "").lower() == "yes":
        return "Cancelled"
    if (_text(voucher, "ISOPTIONAL") or "").lower() == "yes":
        return "Draft"
    return default


def parse_tally_xml(xml_text: str | bytes, customer_ids: dict[str, str] | None = None,
                    ledgers: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return {"invoices", "invoice_items", "payments", "skipped", "warnings"} from a Tally voucher export.
    customer_ids maps Tally party ledger names to customer IDs; unknown names are kept as the name.
    ledgers is the client's ledger_mappings (Day 17); without it the Day 13 behaviour is unchanged."""
    if isinstance(xml_text, bytes):
        if len(xml_text) > MAX_BYTES:
            raise TallyImportError("The Tally export is larger than 20 MB; export a shorter period.")
        xml_text = xml_text.decode("utf-8", errors="replace")
    if len(xml_text) > MAX_BYTES:
        raise TallyImportError("The Tally export is larger than 20 MB; export a shorter period.")
    if not xml_text.strip():
        return {"invoices": [], "invoice_items": [], "payments": [], "skipped": [], "warnings": []}
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", xml_text, re.I):
        raise TallyImportError("The Tally export contains DOCTYPE or ENTITY declarations, which are not accepted.")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        raise TallyImportError("The Tally export is not valid XML.") from None

    customer_ids = customer_ids or {}
    ledgers = ledgers or {}
    sales, ignored = _names(ledgers, "sales_accounts"), _names(ledgers, "ignore_ledgers")
    gst = {kind: _names(ledgers, f"{kind.lower()}_ledgers") or None for kind in ("CGST", "SGST", "IGST")}
    cash, bank = _names(ledgers, "cash_accounts"), _names(ledgers, "bank_accounts")
    mapped = bool(ledgers) and any([sales, cash, bank, *[g for g in gst.values() if g]])
    tables: dict[str, list] = {"invoices": [], "invoice_items": [], "payments": [], "skipped": [], "warnings": []}
    for position, voucher in enumerate(root.iter("VOUCHER"), 1):
        number = _text(voucher, "VOUCHERNUMBER")
        label = number or f"voucher #{position}"
        kind = (_text(voucher, "VOUCHERTYPENAME") or voucher.get("VCHTYPE") or "").strip().lower()
        if kind not in SALES_TYPES | RECEIPT_TYPES:
            continue  # journals, purchases, etc. are not part of these tables yet
        problems = []
        if not number:
            problems.append("no VOUCHERNUMBER")
        raw_date = _text(voucher, "DATE")
        when = _date(raw_date)
        if not raw_date:
            problems.append("no DATE")
        elif not when:
            problems.append(f"invalid DATE '{raw_date[:20]}' (expected YYYYMMDD)")
        party = _text(voucher, "PARTYLEDGERNAME")
        if not party:
            problems.append("no PARTYLEDGERNAME")
        party_amount = None
        for entry in _ledger_entries(voucher):
            if party and _text(entry, "LEDGERNAME") == party:
                party_amount = _amount(_text(entry, "AMOUNT"))
        if party and party_amount is None:
            problems.append("no valid AMOUNT for the party ledger")
        if problems:
            tables["skipped"].append({"voucher": label, "reason": "; ".join(problems)})
            continue

        others = [(_text(e, "LEDGERNAME") or "").strip() for e in _ledger_entries(voucher)]
        others = [name for name in others if name and name != party]
        if kind in SALES_TYPES:
            stock = voucher.findall("ALLINVENTORYENTRIES.LIST") + voucher.findall("INVENTORYENTRIES.LIST")
            ledger_lines = [] if stock else [e for e in _ledger_entries(voucher)
                                             if (_text(e, "LEDGERNAME") or "").strip().lower() in sales]
            if sales and not stock and not ledger_lines:
                tables["skipped"].append({"voucher": label, "reason": "no sales ledger from ledger_mappings."
                                          "sales_accounts (ledgers on it: " + ", ".join(others[:5]) + ")"})
                continue
            if mapped:
                known = sales | ignored | set().union(*[g for g in gst.values() if g])
                for name in others:
                    if name.lower() not in known:
                        tables["warnings"].append(f"{label}: ledger '{name}' is not in ledger_mappings, "
                                                  "so it was not counted")
            tables["invoices"].append({
                "invoice_id": number, "customer_id": customer_ids.get(party, party), "invoice_date": when,
                "status": _status(voucher, "Unpaid"), "total_amount": party_amount,
                "cgst_amount": _gst(voucher, "CGST", gst["CGST"]), "sgst_amount": _gst(voucher, "SGST", gst["SGST"]),
                "igst_amount": _gst(voucher, "IGST", gst["IGST"])})
            for line, item in enumerate(stock, 1):
                revenue = _amount(_text(item, "AMOUNT"))
                if revenue is None:
                    tables["skipped"].append({"voucher": f"{label} line {line}", "reason": "no valid AMOUNT"})
                    continue
                tables["invoice_items"].append({"item_id": f"{number}-{line}", "invoice_id": number,
                                                "item_name": _text(item, "STOCKITEMNAME"),
                                                "revenue": revenue, "cost_amount": None})
            for line, entry in enumerate(ledger_lines, 1):   # Day 17: sales by mapped sales ledger
                revenue = _amount(_text(entry, "AMOUNT"))
                if revenue is None:
                    tables["skipped"].append({"voucher": f"{label} ledger {line}", "reason": "no valid AMOUNT"})
                    continue
                tables["invoice_items"].append({"item_id": f"{number}-L{line}", "invoice_id": number,
                                                "item_name": _text(entry, "LEDGERNAME"),
                                                "revenue": revenue, "cost_amount": None})
        else:
            # One payment row per bill the receipt settles, each with that bill's own amount.
            bills = [(_text(b, "NAME"), _amount(_text(b, "AMOUNT"))) for b in voucher.iter("BILLALLOCATIONS.LIST")]
            bills = [(name, amt) for name, amt in bills if name]
            if not bills:
                tables["skipped"].append({"voucher": label, "reason": "receipt has no bill reference (on account)"})
                continue
            status = "Completed" if _status(voucher, "Completed") == "Completed" else "Failed"
            account_type = None
            if cash or bank:
                for name in others:
                    if name.lower() in cash or name.lower() in bank:
                        account_type = "Cash" if name.lower() in cash else "Bank"
                    elif name.lower() not in ignored:
                        tables["warnings"].append(f"{label}: ledger '{name}' is not a mapped cash or bank "
                                                  "account")
            for i, (bill, amount) in enumerate(bills, 1):
                if amount is None and len(bills) == 1:
                    amount = party_amount  # a single bill without its own AMOUNT takes the receipt total
                if amount is None:
                    tables["skipped"].append({"voucher": f"{label} bill {bill}", "reason": "no valid AMOUNT"})
                    continue
                tables["payments"].append({
                    "payment_id": number if len(bills) == 1 else f"{number}-{i}", "invoice_id": bill,
                    "payment_date": when, "payment_amount": amount, "payment_status": status,
                    "account_type": account_type})
    return tables
