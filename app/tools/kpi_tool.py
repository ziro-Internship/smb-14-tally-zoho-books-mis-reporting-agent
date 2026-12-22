"""compute_kpis: every financial number the agent shows comes from here (Day 7).

calculate_kpis() is plain Python with no database and no LLM, so it is easy to test.
The compute_kpis tool fetches the rows with run_sql (Day 6) and passes them in.
The LLM only chooses the period; it never supplies or calculates a number.

Formulas (DATA_SCHEMA.md section 6, DESIGN.md section 11):
  Revenue            = sum of invoice_items.revenue                  (before GST)
  COGS               = sum of invoice_items.cost_amount
  Gross margin       = Revenue - COGS
  Gross margin %     = Gross margin / Revenue x 100                  (not available if Revenue is 0)
  Output GST         = sum of CGST + SGST + IGST on the invoices
  GST payable        = Output GST - input tax credit                 (only if ITC is given; see below)
  Receivables        = invoice total - Completed payments, for invoices up to the as-of date
  DSO                = Receivables / credit sales in the period x days in the period

Rules: Decimal only, rounded half-up to the paisa; Draft and Cancelled invoices are left out;
only Completed payments count; a missing value makes the KPIs that need it "not available"
(with the reason) instead of being treated as 0.
"""
import json
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from langchain_core.tools import tool

from app.tools.sql_tool import MAX_ROWS, execute_sql

PAISA = Decimal("0.01")
EXCLUDED_STATUSES = {"Draft", "Cancelled"}

REQUIRED_FIELDS = {
    "invoices": ("invoice_id", "customer_id", "invoice_date", "status", "total_amount",
                 "cgst_amount", "sgst_amount", "igst_amount"),
    "invoice_items": ("invoice_id", "revenue", "cost_amount"),
    "payments": ("invoice_id", "payment_date", "payment_amount", "payment_status"),
}

ASSUMPTIONS = [
    "Revenue and COGS are before GST, from invoice lines (DATA_SCHEMA.md section 6).",
    "Draft and Cancelled invoices are excluded; only Completed payments count as received.",
    "All sales are on credit, so DSO uses invoice totals including GST, matching receivables.",
    "Receivables include every unpaid invoice dated on or before the as-of date, not only this period's.",
    "GST payable needs input tax credit (purchase GST), which is not in the dataset. Without it, only "
    "output GST (GST payable before input tax credit) is reported.",
]


class KPIInputError(ValueError):
    """The input data is unusable (wrong shape, bad dates, broken links). Message is safe to show."""


# ---------------------------------------------------------------- small helpers

def money(value: Decimal) -> Decimal:
    return value.quantize(PAISA, rounding=ROUND_HALF_UP)


def to_decimal(value: Any, field: str, row_id: str) -> Decimal | None:
    """Convert a stored value to Decimal. Missing (None or "") returns None, never 0."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise KPIInputError(f"{row_id}: {field} is not a number.")
    try:
        number = Decimal(str(value).strip())  # str() keeps 1976.24 as 1976.24, not a float approximation
    except InvalidOperation:
        raise KPIInputError(f"{row_id}: {field} is not a number ({value!r}).") from None
    if not number.is_finite():
        raise KPIInputError(f"{row_id}: {field} is not a finite number.")
    if number < 0:
        raise KPIInputError(f"{row_id}: {field} is negative ({value}).")
    return number


def to_date(value: Any, field: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise KPIInputError(f"{field} must be a date in YYYY-MM-DD form, got {value!r}.") from None


def percent(part: Decimal, whole: Decimal) -> Decimal | None:
    """part / whole x 100, rounded to 2 places. None when whole is 0 (never divides by zero)."""
    if whole == 0:
        return None
    return money(part / whole * 100)


def _check_rows(name: str, rows: Any) -> list[dict]:
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise KPIInputError(f"{name} must be a list of rows (dicts).")
    for i, row in enumerate(rows):
        missing = [f for f in REQUIRED_FIELDS[name] if f not in row]
        if missing:
            raise KPIInputError(f"{name} row {i + 1} has no {', '.join(missing)} column.")
    return rows


# ---------------------------------------------------------------- the calculation

def calculate_kpis(invoices: list[dict], invoice_items: list[dict], payments: list[dict],
                   period_start: Any, period_end: Any, as_of: Any = None,
                   input_tax_credit: Any = None, top_n: int = 5,
                   rank_by: str = "revenue") -> dict[str, Any]:
    """Calculate the MIS KPIs for invoices dated period_start..period_end (both inclusive).

    invoices, invoice_items, payments: rows with the DATA_SCHEMA.md column names, as returned by
    run_sql or read from the CSVs. Include earlier invoices and their payments too: receivables
    and DSO need them.
    as_of: date for receivables and DSO (default: period_end).
    input_tax_credit: GST paid on purchases for the period, if known.
    top_n, rank_by: how many top customers to list, ranked by "revenue" or "gross_margin".
    Returns Decimal values (None = not available; the reason is in "not_available").
    """
    invoices = _check_rows("invoices", invoices)
    invoice_items = _check_rows("invoice_items", invoice_items)
    payments = _check_rows("payments", payments)
    start, end = to_date(period_start, "period_start"), to_date(period_end, "period_end")
    as_of = to_date(as_of, "as_of") if as_of is not None else end
    if start > end:
        raise KPIInputError("period_start is after period_end.")
    if as_of < end:
        raise KPIInputError("as_of must be on or after period_end.")
    itc = to_decimal(input_tax_credit, "input_tax_credit", "input")
    if not isinstance(top_n, int) or isinstance(top_n, bool) or top_n < 1:
        raise KPIInputError("top_n must be a positive whole number.")
    if rank_by not in ("revenue", "gross_margin"):
        raise KPIInputError("rank_by must be 'revenue' or 'gross_margin'.")

    by_id: dict[str, dict] = {}
    for inv in invoices:
        if inv["invoice_id"] in by_id:
            raise KPIInputError(f"Invoice {inv['invoice_id']} appears twice.")
        by_id[inv["invoice_id"]] = inv
    for row in invoice_items + payments:
        if row["invoice_id"] not in by_id:
            raise KPIInputError(f"A row refers to unknown invoice {row['invoice_id']}.")

    live = {i: inv for i, inv in by_id.items() if inv["status"] not in EXCLUDED_STATUSES}
    in_period = {i: inv for i, inv in live.items() if start <= to_date(inv["invoice_date"], i) <= end}
    not_available: dict[str, str] = {}

    # Revenue, COGS, gross margin (from invoice lines of invoices in the period)
    revenue = cogs = Decimal(0)
    missing_revenue = missing_cost = 0
    trend: dict[date, Decimal] = defaultdict(Decimal)
    cust_rev: dict[str, Decimal] = defaultdict(Decimal)
    cust_cost: dict[str, Decimal | None] = defaultdict(Decimal)
    for line in invoice_items:
        inv = in_period.get(line["invoice_id"])
        if inv is None:
            continue
        line_id = line.get("item_id", line["invoice_id"])
        rev = to_decimal(line["revenue"], "revenue", line_id)
        cost = to_decimal(line["cost_amount"], "cost_amount", line_id)
        if rev is None:
            missing_revenue += 1
        else:
            revenue += rev
            trend[to_date(inv["invoice_date"], line_id)] += rev
            cust_rev[inv["customer_id"]] += rev
        if cost is None:
            missing_cost += 1
            cust_cost[inv["customer_id"]] = None
        else:
            cogs += cost
            if cust_cost[inv["customer_id"]] is not None:
                cust_cost[inv["customer_id"]] += cost

    if missing_revenue:
        not_available["revenue"] = f"{missing_revenue} invoice line(s) have no revenue value."
        revenue_v = None
    else:
        revenue_v = money(revenue)
    if missing_cost:
        not_available["cogs"] = f"{missing_cost} invoice line(s) have no cost value, so COGS is incomplete."
        cogs_v = None
    else:
        cogs_v = money(cogs)

    margin_v = margin_pct = None
    if revenue_v is not None and cogs_v is not None:
        margin_v = revenue_v - cogs_v
        margin_pct = percent(margin_v, revenue_v)
        if margin_pct is None:
            not_available["gross_margin_pct"] = "Revenue for the period is 0, so a margin % cannot be calculated."
    else:
        not_available["gross_margin"] = "Needs both revenue and COGS."
        not_available["gross_margin_pct"] = "Needs both revenue and COGS."

    # GST (from invoices in the period)
    cgst = sgst = igst = Decimal(0)
    gst_missing = 0
    for i, inv in in_period.items():
        parts = [to_decimal(inv[f], f, i) for f in ("cgst_amount", "sgst_amount", "igst_amount")]
        if any(p is None for p in parts):
            gst_missing += 1
            continue
        cgst, sgst, igst = cgst + parts[0], sgst + parts[1], igst + parts[2]
    if gst_missing:
        gst = None
        gst_payable = carried = None
        not_available["gst"] = f"{gst_missing} invoice(s) have a missing GST amount."
    else:
        output_gst = money(cgst + sgst + igst)
        gst = {"cgst": money(cgst), "sgst": money(sgst), "igst": money(igst), "output_total": output_gst}
        if itc is None:
            gst_payable = carried = None
            not_available["gst_payable"] = ("Input tax credit is not in the data, so only GST payable before "
                                            "input tax credit (output GST) is shown.")
        else:
            gst_payable = money(max(output_gst - itc, Decimal(0)))
            carried = money(max(itc - output_gst, Decimal(0)))

    # Receivables at as_of, and DSO
    received: dict[str, Decimal] = defaultdict(Decimal)
    for p in payments:
        if p["payment_status"] != "Completed" or p["invoice_id"] not in live:
            continue
        if to_date(p["payment_date"], p.get("payment_id", "payment")) <= as_of:
            amount = to_decimal(p["payment_amount"], "payment_amount", p.get("payment_id", "payment"))
            if amount is not None:
                received[p["invoice_id"]] += amount
    receivables: Decimal | None = Decimal(0)
    credit_sales: Decimal | None = Decimal(0)
    for i, inv in live.items():
        if to_date(inv["invoice_date"], i) > as_of:
            continue
        total = to_decimal(inv["total_amount"], "total_amount", i)
        if total is None:
            receivables = credit_sales = None
            not_available["receivables"] = f"Invoice {i} has no total amount."
            break
        receivables += max(total - received[i], Decimal(0))
        if i in in_period:
            credit_sales += total
    days = (end - start).days + 1
    dso = None
    if receivables is None:
        not_available["dso_days"] = "Needs receivables."
    elif credit_sales == 0:
        not_available["dso_days"] = "No sales in the period, so DSO cannot be calculated."
    else:
        dso = money(receivables / credit_sales * days)

    customers = []
    for cid, rev in cust_rev.items():
        cost = cust_cost.get(cid)
        gm = None if cost is None or missing_revenue else money(rev - cost)
        customers.append({"customer_id": cid, "revenue": money(rev), "gross_margin": gm,
                          "gross_margin_pct": None if gm is None else percent(gm, money(rev))})
    if rank_by == "gross_margin" and any(c["gross_margin"] is None for c in customers):
        not_available["top_customers"] = "Some customers have no cost data, so they can't be ranked by gross margin."
        top_customers = []
    else:
        top_customers = sorted(customers, key=lambda c: (-c[rank_by], c["customer_id"]))[:top_n]

    return {
        "period": {"start": start, "end": end, "as_of": as_of, "days": days},
        "invoice_count": len(in_period),
        "revenue": revenue_v,
        "cogs": cogs_v,
        "gross_margin": margin_v,
        "gross_margin_pct": margin_pct,
        "gst": gst,
        "gst_payable_before_itc": gst["output_total"] if gst else None,
        "input_tax_credit": money(itc) if itc is not None else None,
        "gst_payable": gst_payable,
        "itc_carried_forward": carried,
        "receivables": money(receivables) if receivables is not None else None,
        "credit_sales": money(credit_sales) if credit_sales is not None else None,
        "dso_days": dso,
        "sales_trend": [{"date": d, "revenue": money(v)} for d, v in sorted(trend.items())],
        "top_customers": top_customers,
        "top_customers_ranked_by": rank_by,
        "not_available": not_available,
        "assumptions": ASSUMPTIONS,
    }


# ---------------------------------------------------------------- the tool (fetches rows with run_sql)

def kpi_queries(period_start: Any, period_end: Any, as_of: Any = None) -> dict[str, tuple[str, dict]]:
    """The read-only queries calculate_kpis needs, as {table: (sql, params)}. Shared by the
    compute_kpis tool and the graph's sql_node, so both fetch exactly the same rows."""
    end = to_date(period_end, "period_end")
    cutoff = to_date(as_of, "as_of") if as_of else end
    queries = {
        "invoices": ("SELECT invoice_id, customer_id, invoice_date, status, total_amount, cgst_amount, "
                     "sgst_amount, igst_amount FROM invoices WHERE invoice_date <= :cutoff"),
        "invoice_items": ("SELECT it.item_id, it.invoice_id, it.revenue, it.cost_amount FROM invoice_items it "
                          "JOIN invoices i ON i.invoice_id = it.invoice_id "
                          "WHERE i.invoice_date BETWEEN :start AND :end"),
        "payments": ("SELECT p.payment_id, p.invoice_id, p.payment_date, p.payment_amount, p.payment_status "
                     "FROM payments p JOIN invoices i ON i.invoice_id = p.invoice_id "
                     "WHERE i.invoice_date <= :cutoff AND p.payment_date <= :cutoff"),
    }
    params = {"start": str(to_date(period_start, "period_start")), "end": str(end), "cutoff": str(cutoff)}
    return {name: (sql, {k: v for k, v in params.items() if f":{k}" in sql}) for name, sql in queries.items()}


def kpis_for_period(period_start: str, period_end: str, as_of: str | None = None,
                    input_tax_credit: str | None = None) -> dict[str, Any]:
    """Fetch the rows needed with run_sql's execute_sql, then calculate. Raises KPIInputError."""
    rows = {}
    for name, (sql, params) in kpi_queries(period_start, period_end, as_of).items():
        result = execute_sql(sql, params)
        if "error" in result:
            raise KPIInputError(f"Could not read {name}: {result['error']}")
        if result["truncated"]:
            raise KPIInputError(f"More than {MAX_ROWS} {name} rows; use a shorter period.")
        rows[name] = result["rows"]
    return calculate_kpis(rows["invoices"], rows["invoice_items"], rows["payments"],
                          period_start, period_end, as_of, input_tax_credit)


def to_json(kpis: dict[str, Any]) -> str:
    """Decimals and dates as strings, so no float rounding sneaks in."""
    return json.dumps(kpis, default=str, ensure_ascii=False)


@tool
def compute_kpis(period_start: str, period_end: str, as_of: str | None = None,
                 input_tax_credit: str | None = None) -> str:
    """Calculate sales, COGS, gross margin, gross margin %, output GST, GST payable, receivables and
    DSO for invoices dated period_start..period_end (YYYY-MM-DD, both inclusive).

    as_of: date for receivables and DSO (default period_end). input_tax_credit: purchase GST for the
    period, only if the user gives it. Returns JSON; money as strings in rupees. Use these numbers
    exactly as returned: never recalculate or round them yourself. "not_available" explains any
    KPI that could not be calculated.
    """
    try:
        return to_json(kpis_for_period(period_start, period_end, as_of, input_tax_credit))
    except KPIInputError as e:
        return json.dumps({"error": str(e)})
