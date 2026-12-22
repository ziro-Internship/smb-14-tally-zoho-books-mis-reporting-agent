import json

from app.tools.example_tool import lookup_record, send_message


def test_lookup_finds_by_city():
    hits = json.loads(lookup_record.invoke({"query": "Hyderabad"}))
    assert hits, "expected at least one record in Hyderabad"
    assert all(h["city"] == "Hyderabad" for h in hits)
    assert len(hits) <= 5


def test_lookup_empty_query_returns_nothing():
    assert lookup_record.invoke({"query": "  "}) == "[]"


def test_send_message_is_demo_only():
    assert "(demo)" in send_message.invoke({"to": "Ravi", "text": "hello"})


# ================================================================ Day 7: compute_kpis
# Uses the Day 3 worked example (DATA_SCHEMA.md sections 4 and 6), so every expected value
# below can be checked by hand. Period Q1 FY 2025-26: 2025-04-01 to 2025-06-30 (91 days).
import copy
from decimal import Decimal

import pytest

from app.tools.kpi_tool import KPIInputError, calculate_kpis, compute_kpis

INVOICES = [
    {"invoice_id": "INV-2025-0001", "customer_id": "C001", "invoice_date": "2025-04-05", "status": "Paid",
     "total_amount": "47200.00", "cgst_amount": "3600.00", "sgst_amount": "3600.00", "igst_amount": "0.00"},
    {"invoice_id": "INV-2025-0002", "customer_id": "C002", "invoice_date": "2025-05-12", "status": "Partially Paid",
     "total_amount": "53760.00", "cgst_amount": "2880.00", "sgst_amount": "2880.00", "igst_amount": "0.00"},
    {"invoice_id": "INV-2025-0003", "customer_id": "C003", "invoice_date": "2025-06-20", "status": "Unpaid",
     "total_amount": "63000.00", "cgst_amount": "0.00", "sgst_amount": "0.00", "igst_amount": "3000.00"},
]
ITEMS = [
    {"item_id": "IT001", "invoice_id": "INV-2025-0001", "revenue": "40000.00", "cost_amount": "28000.00"},
    {"item_id": "IT002", "invoice_id": "INV-2025-0002", "revenue": "48000.00", "cost_amount": "34000.00"},
    {"item_id": "IT003", "invoice_id": "INV-2025-0003", "revenue": "60000.00", "cost_amount": "49500.00"},
]
PAYMENTS = [
    {"payment_id": "PAY-2025-0001", "invoice_id": "INV-2025-0001", "payment_date": "2025-04-28",
     "payment_amount": "47200.00", "payment_status": "Completed"},
    {"payment_id": "PAY-2025-0002", "invoice_id": "INV-2025-0002", "payment_date": "2025-06-05",
     "payment_amount": "30000.00", "payment_status": "Completed"},
    {"payment_id": "PAY-2025-0003", "invoice_id": "INV-2025-0003", "payment_date": "2025-07-15",
     "payment_amount": "63000.00", "payment_status": "Failed"},
]
Q1 = ("2025-04-01", "2025-06-30")


def kpis(invoices=None, items=None, payments=None, period=Q1, **kw):
    return calculate_kpis(copy.deepcopy(invoices or INVOICES), copy.deepcopy(items or ITEMS),
                          copy.deepcopy(payments if payments is not None else PAYMENTS), *period, **kw)


# 1. Sales
def test_sales_is_sum_of_line_revenue():
    k = kpis()
    assert k["revenue"] == Decimal("148000.00")
    assert k["invoice_count"] == 3
    assert k["cogs"] == Decimal("111500.00")


def test_sales_only_counts_invoices_in_period():
    k = kpis(period=("2025-05-01", "2025-05-31"))
    assert k["revenue"] == Decimal("48000.00")
    assert k["invoice_count"] == 1


def test_draft_and_cancelled_invoices_are_excluded():
    invoices = INVOICES + [dict(INVOICES[0], invoice_id="INV-X", status="Cancelled")]
    items = ITEMS + [dict(ITEMS[0], item_id="ITX", invoice_id="INV-X")]
    assert kpis(invoices, items)["revenue"] == Decimal("148000.00")


# 2-3. Gross margin
def test_gross_margin_amount():
    assert kpis()["gross_margin"] == Decimal("36500.00")


def test_gross_margin_percentage():
    assert kpis()["gross_margin_pct"] == Decimal("24.66")  # 36,500 / 1,48,000 x 100


def test_top_customers_ranked_by_revenue_with_margin():
    top = kpis()["top_customers"]
    assert [(c["customer_id"], c["revenue"], c["gross_margin"], c["gross_margin_pct"]) for c in top] == [
        ("C003", Decimal("60000.00"), Decimal("10500.00"), Decimal("17.50")),
        ("C002", Decimal("48000.00"), Decimal("14000.00"), Decimal("29.17")),
        ("C001", Decimal("40000.00"), Decimal("12000.00"), Decimal("30.00")),
    ]


# 4. DSO
def test_dso():
    k = kpis()
    assert k["receivables"] == Decimal("86760.00")   # 0 + 23,760 + 63,000 (the failed cheque doesn't count)
    assert k["credit_sales"] == Decimal("163960.00")
    assert k["dso_days"] == Decimal("48.15")         # 86,760 / 1,63,960 x 91 days


def test_receivables_only_count_payments_up_to_as_of():
    # As of 2025-04-30, invoice 1 is paid (04-28) but invoice 2's payment (06-05) hasn't happened yet.
    k = kpis(period=("2025-04-01", "2025-04-30"))
    assert k["receivables"] == Decimal("0.00")
    k = kpis(period=("2025-05-01", "2025-05-31"))
    assert k["receivables"] == Decimal("53760.00")


# 5. GST
def test_output_gst():
    gst = kpis()["gst"]
    assert gst == {"cgst": Decimal("6480.00"), "sgst": Decimal("6480.00"), "igst": Decimal("3000.00"),
                   "output_total": Decimal("15960.00")}


def test_gst_payable_after_input_tax_credit():
    k = kpis(input_tax_credit="5000")
    assert k["gst_payable"] == Decimal("10960.00")
    assert k["itc_carried_forward"] == Decimal("0.00")


def test_gst_payable_never_negative_excess_credit_carried_forward():
    k = kpis(input_tax_credit="20000.00")
    assert k["gst_payable"] == Decimal("0.00")
    assert k["itc_carried_forward"] == Decimal("4040.00")


def test_gst_payable_not_invented_without_input_tax_credit():
    k = kpis()
    assert k["gst_payable"] is None
    assert "gst_payable" in k["not_available"]
    assert k["gst_payable_before_itc"] == Decimal("15960.00")


# 6. Zero revenue
def test_zero_revenue_period_does_not_divide_by_zero():
    k = kpis(period=("2025-01-01", "2025-01-31"))
    assert k["revenue"] == Decimal("0.00")
    assert k["gross_margin"] == Decimal("0.00")
    assert k["gross_margin_pct"] is None and "gross_margin_pct" in k["not_available"]
    assert k["dso_days"] is None and "dso_days" in k["not_available"]
    assert k["top_customers"] == [] and k["sales_trend"] == []


def test_zero_value_invoice_lines():
    items = [dict(i, revenue="0.00", cost_amount="0.00") for i in ITEMS]
    k = kpis(items=items)
    assert k["revenue"] == Decimal("0.00")
    assert k["gross_margin_pct"] is None


# 7. Invalid or missing inputs
def test_missing_cost_makes_margin_not_available_instead_of_zero():
    items = [ITEMS[0], dict(ITEMS[1], cost_amount=None), ITEMS[2]]
    k = kpis(items=items)
    assert k["revenue"] == Decimal("148000.00")
    assert k["cogs"] is None and k["gross_margin"] is None and k["gross_margin_pct"] is None
    assert "cogs" in k["not_available"]


def test_missing_gst_amount_is_not_treated_as_zero():
    invoices = [INVOICES[0], dict(INVOICES[1], cgst_amount=""), INVOICES[2]]
    k = kpis(invoices=invoices)
    assert k["gst"] is None and "gst" in k["not_available"]


@pytest.mark.parametrize("change, message", [
    (lambda inv, it, pay: it[0].update(revenue="abc"), "not a number"),
    (lambda inv, it, pay: it[0].update(revenue="-5"), "negative"),
    (lambda inv, it, pay: inv[0].pop("total_amount"), "no total_amount column"),
    (lambda inv, it, pay: inv[1].update(invoice_id="INV-2025-0001"), "appears twice"),
    (lambda inv, it, pay: pay[0].update(invoice_id="INV-NOPE"), "unknown invoice"),
    (lambda inv, it, pay: inv[0].update(invoice_date="05/04/2025"), "YYYY-MM-DD"),
])
def test_invalid_rows_are_rejected(change, message):
    inv, it, pay = copy.deepcopy(INVOICES), copy.deepcopy(ITEMS), copy.deepcopy(PAYMENTS)
    change(inv, it, pay)
    with pytest.raises(KPIInputError, match=message):
        calculate_kpis(inv, it, pay, *Q1)


@pytest.mark.parametrize("args, message", [
    (("2025-06-30", "2025-04-01"), "after period_end"),
    (("2025-13-01", "2025-06-30"), "YYYY-MM-DD"),
    (("", "2025-06-30"), "YYYY-MM-DD"),
])
def test_invalid_periods_are_rejected(args, message):
    with pytest.raises(KPIInputError, match=message):
        calculate_kpis(INVOICES, ITEMS, PAYMENTS, *args)


def test_wrong_input_types_are_rejected():
    with pytest.raises(KPIInputError):
        calculate_kpis("not a list", ITEMS, PAYMENTS, *Q1)
    with pytest.raises(KPIInputError):
        calculate_kpis(INVOICES, ITEMS, PAYMENTS, *Q1, input_tax_credit="lots")


def test_inputs_are_not_modified():
    inv, it, pay = copy.deepcopy(INVOICES), copy.deepcopy(ITEMS), copy.deepcopy(PAYMENTS)
    calculate_kpis(inv, it, pay, *Q1)
    assert (inv, it, pay) == (INVOICES, ITEMS, PAYMENTS)


# The tool on the real Day 4 data must match the figures published in DATA_CARD.md section 5.
def test_tool_matches_data_card_on_real_data():
    result = json.loads(compute_kpis.invoke({"period_start": "2025-01-01", "period_end": "2025-12-31"}))
    if "error" in result and "not found" in result["error"]:
        pytest.skip("run scripts/generate_data.py first")
    assert result["revenue"] == "19223123.00"
    assert result["cogs"] == "14717974.20"
    assert result["gross_margin"] == "4505148.80"
    assert result["gross_margin_pct"] == "23.44"
    assert result["gst"]["output_total"] == "2661223.06"
    assert result["receivables"] == "5754961.09"


def test_tool_returns_safe_error_for_bad_period():
    result = json.loads(compute_kpis.invoke({"period_start": "2025-06-30", "period_end": "2025-04-01"}))
    assert result == {"error": "period_start is after period_end."}


# ================================================================ Day 9: top customers by gross margin
# Day 3 sample: C001 sales 40,000 margin 12,000; C002 sales 48,000 margin 14,000; C003 sales 60,000 margin 10,500.

def test_top_customers_rank_by_revenue_by_default():
    k = kpis()
    assert [c["customer_id"] for c in k["top_customers"]] == ["C003", "C002", "C001"]
    assert k["top_customers_ranked_by"] == "revenue"


def test_top_customers_rank_by_gross_margin():
    k = kpis(rank_by="gross_margin")
    assert [(c["customer_id"], c["gross_margin"]) for c in k["top_customers"]] == [
        ("C002", Decimal("14000.00")), ("C001", Decimal("12000.00")), ("C003", Decimal("10500.00"))]
    assert k["top_customers"][0]["gross_margin_pct"] == Decimal("29.17")
    assert k["top_customers_ranked_by"] == "gross_margin"


def test_top_n_limits_the_list():
    assert [c["customer_id"] for c in kpis(rank_by="gross_margin", top_n=2)["top_customers"]] == ["C002", "C001"]


def test_gross_margin_ranking_needs_every_cost():
    items = copy.deepcopy(ITEMS)
    items[2]["cost_amount"] = None
    k = kpis(items=items, rank_by="gross_margin")
    assert k["top_customers"] == []
    assert "top_customers" in k["not_available"]


@pytest.mark.parametrize("kw", [{"rank_by": "profit"}, {"top_n": 0}, {"top_n": True}, {"top_n": "5"}])
def test_bad_ranking_arguments_are_refused(kw):
    with pytest.raises(KPIInputError):
        kpis(**kw)
