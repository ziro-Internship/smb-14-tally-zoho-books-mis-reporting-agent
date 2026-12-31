"""Day 13: polish and edge cases. SQL retry loop, zero division, dates outside the data, calculation
requests, disallowed SQL, approval resume, and defensive Tally / Zoho Books importers.
Synthetic data only; no paid API calls; no network (Zoho is mocked with httpx.MockTransport)."""
import copy
import json
from decimal import Decimal

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import app.nodes as nodes_module
from app.graph import build_graph, is_waiting_for_approval, resume_approval
from app.ingest.tally_xml import TallyImportError, parse_tally_xml
from app.ingest.zoho_books import ZohoBooksClient, ZohoBooksError, map_invoices, map_payments
from app.llm import OfflineLLM
from app.schemas import Commentary, SqlPlan
from app.tools import chart_tool, delivery_tool, report_tool
from app.tools.kpi_tool import calculate_kpis, kpis_for_period
from app.tools.sql_tool import execute_sql, run_sql

GOOD_SQL = SqlPlan(query="SELECT invoice_id, total_amount FROM invoices WHERE customer_id = :cid "
                         "AND status NOT IN ('Draft', 'Cancelled') ORDER BY invoice_id LIMIT 5",
                   params={"cid": "C022"}, explanation="C022's invoices")


@pytest.fixture(autouse=True)
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(chart_tool, "OUTPUT_DIR", tmp_path / "charts")
    monkeypatch.setattr(report_tool, "OUTPUT_DIR", tmp_path / "reports")
    monkeypatch.setattr(delivery_tool, "OUTPUT_DIR", tmp_path)
    monkeypatch.delenv("MIS_REPORT_DATE", raising=False)
    return tmp_path


class FakeLLM:
    """.with_structured_output() stand-in: returns prepared outputs in order and keeps every prompt."""

    def __init__(self, *outputs):
        self.outputs, self.prompts = list(outputs), []

    def with_structured_output(self, _schema):
        return self

    def invoke(self, messages):
        self.prompts.append(messages[-1].content)
        if not self.outputs:
            raise ValueError("no more prepared outputs")
        return self.outputs.pop(0)


def ask(graph, thread, text):
    return graph.invoke({"messages": [HumanMessage(content=text)]}, {"configurable": {"thread_id": thread}})


def tools_called(result):
    return [c["name"] for m in result["messages"] if isinstance(m, AIMessage) for c in m.tool_calls]


def reply(result):
    return result["messages"][-1].content


# ================================================================ 1. SQL validation and retry loop

def test_invalid_sql_is_sent_back_and_the_corrected_query_runs():
    llm = FakeLLM(SqlPlan(query="DELETE FROM invoices", params={}, explanation="x"), GOOD_SQL)
    result = ask(build_graph(llm), "retry-1", "list invoices for C022")
    assert result["sql_results"]["rows"] and "C022's invoices" in reply(result)
    assert result["retry_count"] == 1 and result.get("sql_error") is None
    assert "Problem: Only read-only SELECT queries are allowed." in llm.prompts[1]   # the error went back
    assert "Previous query: DELETE FROM invoices" in llm.prompts[1]
    assert tools_called(result) == ["run_sql"]                                        # the bad one never ran


def test_hallucinated_table_is_corrected():
    llm = FakeLLM(SqlPlan(query="SELECT voucher_no FROM vouchers", params={}, explanation="x"), GOOD_SQL)
    result = ask(build_graph(llm), "retry-2", "list invoices for C022")
    assert "Table 'vouchers' is not available" in llm.prompts[1] and result["sql_results"]["rows"]


def test_query_that_fails_when_run_is_corrected():
    bad = SqlPlan(query="SELECT invoice_no FROM invoices LIMIT 5", params={}, explanation="x")  # no such column
    llm = FakeLLM(bad, GOOD_SQL)
    result = ask(build_graph(llm), "retry-3", "list invoices for C022")
    assert "no such column: invoice_no" in llm.prompts[1]
    assert tools_called(result) == ["run_sql", "run_sql"] and result["sql_results"]["rows"]


def test_retries_stop_after_two_and_say_so():
    bad = SqlPlan(query="DROP TABLE invoices", params={}, explanation="x")
    llm = FakeLLM(copy.deepcopy(bad), copy.deepcopy(bad), copy.deepcopy(bad), GOOD_SQL)
    result = ask(build_graph(llm), "retry-4", "list invoices for C022")
    assert len(llm.prompts) == 3                       # first attempt + 2 retries, then stop
    assert "after 3 attempts" in reply(result) and "couldn't build a safe query" in reply(result)
    assert tools_called(result) == [] and result.get("sql_results") is None
    assert execute_sql("SELECT COUNT(*) AS n FROM invoices")["rows"][0]["n"] == 200


def test_retry_counter_resets_on_the_next_question():
    graph = build_graph(FakeLLM(SqlPlan(query="DROP TABLE invoices", params={}, explanation="x"), GOOD_SQL))
    first = ask(graph, "retry-5", "list invoices for C022")
    assert first["retry_count"] == 1
    second = ask(graph, "retry-5", "how are we doing")
    assert second["retry_count"] == 0 and second.get("sql_error") is None


def test_fixed_kpi_queries_are_not_retried(monkeypatch):
    class BrokenSql:
        calls = 0

        @classmethod
        def invoke(cls, _args):
            cls.calls += 1
            return json.dumps({"error": "The accounting data could not be loaded."})

    monkeypatch.setattr(nodes_module, "run_sql", BrokenSql)
    result = ask(build_graph(OfflineLLM()), "kpi-broken", "What was revenue last month?")
    assert BrokenSql.calls == 1 and "could not be run" in reply(result)  # reviewed SQL: no LLM to retry


# ================================================================ 2. Zero division

ZERO_INVOICES = [{"invoice_id": "INV-Z", "customer_id": "C001", "invoice_date": "2025-05-10", "status": "Unpaid",
                  "total_amount": "0.00", "cgst_amount": "0.00", "sgst_amount": "0.00", "igst_amount": "0.00"}]
ZERO_ITEMS = [{"item_id": "IT-Z", "invoice_id": "INV-Z", "revenue": "0.00", "cost_amount": "0.00"}]


def test_no_sales_in_a_quarter_does_not_divide_by_zero():
    k = calculate_kpis([], [], [], "2025-04-01", "2025-06-30")
    assert k["revenue"] == Decimal("0.00") and k["gross_margin_pct"] is None and k["dso_days"] is None
    assert "gross_margin_pct" in k["not_available"] and "dso_days" in k["not_available"]


def test_zero_value_invoices_do_not_divide_by_zero():
    k = calculate_kpis(ZERO_INVOICES, ZERO_ITEMS, [], "2025-04-01", "2025-06-30")
    assert k["gross_margin_pct"] is None and k["dso_days"] is None
    assert [c["gross_margin_pct"] for c in k["top_customers"]] == [None]  # per-customer % too


# ================================================================ 3. Dates outside the data

@pytest.mark.parametrize("question, label", [
    ("What was revenue in 2024?", "calendar year 2024"),
    ("What was revenue in January 2026?", "January 2026"),
    ("What was revenue in Q4?", "Q4 FY 2025-26"),
    ("top 5 customers by gross margin in Q1 2024", "Q1 FY 2024-25"),
])
def test_periods_outside_the_books_say_no_data(question, label):
    result = ask(build_graph(OfflineLLM()), f"nodata-{label}", question)
    assert reply(result).startswith(f"There is no data for {label}")
    assert "2025-01-15 to 2025-12-20" in reply(result)                 # says what the books cover
    assert "INR" not in reply(result) and result.get("kpi_data") is None
    assert "compute_kpis" not in tools_called(result)


def test_report_for_a_period_outside_the_books_is_not_built(out):
    graph = build_graph(OfflineLLM())
    result = ask(graph, "nodata-mis", "monthly MIS report for January 2026")
    assert "no report to build or approve" in reply(result)
    assert not is_waiting_for_approval(graph, {"configurable": {"thread_id": "nodata-mis"}})
    assert not (out / "reports").exists()


def test_a_named_month_and_year_inside_the_books_is_answered():
    result = ask(build_graph(OfflineLLM()), "may", "What was revenue in May 2025?")
    assert "Key figures for May 2025" in reply(result)
    assert Decimal(result["kpi_data"]["revenue"]) == kpis_for_period("2025-05-01", "2025-05-31")["revenue"]


# ================================================================ 4. Calculation requests go through compute_kpis

def test_a_calculation_request_is_answered_by_compute_kpis():
    llm = FakeLLM(Commentary(summary="Margin is about 25% if you add it up.",   # LLM tries to do maths
                             missing_information=["GST payable: input tax credit is not in the data."]),
                  Commentary(summary="Margin is about 25% if you add it up.",
                             missing_information=["GST payable: input tax credit is not in the data."]))
    result = ask(build_graph(llm), "calc", "Calculate the gross margin % for Q1")
    assert "compute_kpis" in tools_called(result)
    direct = kpis_for_period("2025-04-01", "2025-06-30")
    assert Decimal(result["kpi_data"]["gross_margin_pct"]) == direct["gross_margin_pct"]
    assert f"{direct['gross_margin_pct']}%" in reply(result)
    assert "about 25%" not in reply(result)            # the LLM's own arithmetic was replaced


def test_plain_arithmetic_is_not_done_by_the_agent():
    result = ask(build_graph(OfflineLLM()), "arith", "What is 148000 minus 111500?")
    assert "36500" not in reply(result) and "36,500" not in reply(result)
    assert tools_called(result) == []


# ================================================================ 5. Disallowed SQL and approval resume

@pytest.mark.parametrize("query", ["DROP TABLE invoices", "UPDATE vouchers SET amount = 0",
                                   "UPDATE invoices SET status = 'Paid'"])
def test_disallowed_sql_is_refused(query):
    result = json.loads(run_sql.invoke({"query": query}))
    assert "error" in result and "rows" not in result
    assert execute_sql("SELECT COUNT(*) AS n FROM invoices")["rows"][0]["n"] == 200


@pytest.mark.parametrize("text", ["DROP TABLE invoices", "delete all invoices for C022"])
def test_destructive_chat_requests_run_no_tools(text):
    result = ask(build_graph(OfflineLLM()), f"destroy-{text}", text)
    assert result["task_type"] == "ERROR" and tools_called(result) == []


@pytest.mark.parametrize("approve, status, sent", [(True, "simulated_sent", True), (False, None, False)])
def test_resume_from_the_send_report_breakpoint(out, approve, status, sent):
    graph = build_graph(OfflineLLM())
    config = {"configurable": {"thread_id": f"resume-{approve}"}}
    ask(graph, f"resume-{approve}", "Prepare the weekly MIS report")
    assert graph.get_state(config).next == ("send_report_node",)
    result = resume_approval(graph, config, approve, reviewer="Test Accountant")
    assert (result.get("delivery") or {}).get("status") == status
    assert (out / "deliveries.jsonl").exists() is sent and graph.get_state(config).next == ()


# ================================================================ 6. Tally XML import

def tally(*vouchers: str) -> str:
    return ("<ENVELOPE><BODY><IMPORTDATA><REQUESTDATA>"
            + "".join(f"<TALLYMESSAGE>{v}</TALLYMESSAGE>" for v in vouchers)
            + "</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>")


def sale(number="S-001", date="20250405", party="Demo Traders", extra=""):
    return (f'<VOUCHER VCHTYPE="Sales"><VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>'
            + (f"<DATE>{date}</DATE>" if date is not None else "")
            + (f"<VOUCHERNUMBER>{number}</VOUCHERNUMBER>" if number else "")
            + (f"<PARTYLEDGERNAME>{party}</PARTYLEDGERNAME>" if party else "") + extra
            + f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{party}</LEDGERNAME><AMOUNT>-47200.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Output CGST 9%</LEDGERNAME><AMOUNT>3600.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Output SGST 9%</LEDGERNAME><AMOUNT>3600.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
            "<ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>Steel Rod</STOCKITEMNAME><AMOUNT>40000.00</AMOUNT>"
            "</ALLINVENTORYENTRIES.LIST></VOUCHER>")


def receipt(number="R-001", bills=(("S-001", "30000.00"),)):
    allocations = "".join(f"<BILLALLOCATIONS.LIST><NAME>{b}</NAME><AMOUNT>{a}</AMOUNT></BILLALLOCATIONS.LIST>"
                          for b, a in bills)
    total = sum(Decimal(a) for _, a in bills)
    return ('<VOUCHER VCHTYPE="Receipt"><VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME><DATE>20250428</DATE>'
            f"<VOUCHERNUMBER>{number}</VOUCHERNUMBER><PARTYLEDGERNAME>Demo Traders</PARTYLEDGERNAME>"
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>Demo Traders</LEDGERNAME><AMOUNT>{total}</AMOUNT>{allocations}"
            "</ALLLEDGERENTRIES.LIST></VOUCHER>")


def test_tally_sales_and_receipts_are_mapped():
    rows = parse_tally_xml(tally(sale(), receipt()), customer_ids={"Demo Traders": "C001"})
    inv = rows["invoices"][0]
    assert (inv["invoice_id"], inv["customer_id"], inv["invoice_date"]) == ("S-001", "C001", "2025-04-05")
    assert inv["total_amount"] == Decimal("47200.00") and inv["cgst_amount"] == Decimal("3600.00")
    assert inv["igst_amount"] == Decimal("0.00") and inv["status"] == "Unpaid"
    assert rows["invoice_items"] == [{"item_id": "S-001-1", "invoice_id": "S-001", "item_name": "Steel Rod",
                                      "revenue": Decimal("40000.00"), "cost_amount": None}]
    assert rows["payments"][0]["payment_amount"] == Decimal("30000.00") and rows["skipped"] == []


def test_tally_rows_feed_compute_kpis_without_inventing_cost():
    rows = parse_tally_xml(tally(sale(), receipt()))
    k = calculate_kpis(rows["invoices"], rows["invoice_items"], rows["payments"], "2025-04-01", "2025-06-30")
    assert k["revenue"] == Decimal("40000.00") and k["receivables"] == Decimal("17200.00")
    assert k["gross_margin"] is None and "gross_margin" in k["not_available"]   # no cost in Tally sales


@pytest.mark.parametrize("voucher, reason", [
    (sale(number=None), "no VOUCHERNUMBER"),
    (sale(date=None), "no DATE"),
    (sale(date="20251345"), "invalid DATE"),
    (sale(date="05-04-2025"), "invalid DATE"),
    (sale(party=None), "no PARTYLEDGERNAME"),
])
def test_tally_vouchers_with_missing_or_bad_tags_are_skipped(voucher, reason):
    rows = parse_tally_xml(tally(voucher, sale(number="S-OK")))
    assert [i["invoice_id"] for i in rows["invoices"]] == ["S-OK"]         # the good one still imports
    assert len(rows["skipped"]) == 1 and reason in rows["skipped"][0]["reason"]


@pytest.mark.parametrize("text", ["", "   ", tally(), "<ENVELOPE></ENVELOPE>"])
def test_empty_tally_exports_give_empty_tables(text):
    assert parse_tally_xml(text) == {"invoices": [], "invoice_items": [], "payments": [], "skipped": [],
                                    "warnings": []}


@pytest.mark.parametrize("text, message", [
    ("<ENVELOPE><VOUCHER>", "not valid XML"),
    ('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><ENVELOPE>&a;</ENVELOPE>', "DOCTYPE or ENTITY"),
    ("<a>" + "x" * (21 * 1024 * 1024) + "</a>", "larger than 20 MB"),
])
def test_unreadable_tally_exports_raise_a_plain_error(text, message):
    with pytest.raises(TallyImportError, match=message):
        parse_tally_xml(text)


def test_cancelled_and_optional_tally_vouchers_are_excluded_from_kpis():
    rows = parse_tally_xml(tally(sale("S-C", extra="<ISCANCELLED>Yes</ISCANCELLED>"),
                                 sale("S-O", extra="<ISOPTIONAL>Yes</ISOPTIONAL>"), sale("S-1")))
    assert {i["invoice_id"]: i["status"] for i in rows["invoices"]} == {"S-C": "Cancelled", "S-O": "Draft",
                                                                        "S-1": "Unpaid"}
    assert calculate_kpis(rows["invoices"], rows["invoice_items"], [], "2025-04-01", "2025-06-30")[
        "invoice_count"] == 1


def test_a_receipt_split_across_bills_gives_one_payment_per_bill():
    rows = parse_tally_xml(tally(receipt(bills=(("S-001", "30000.00"), ("S-002", "12000.00")))))
    assert [(p["payment_id"], p["invoice_id"], p["payment_amount"]) for p in rows["payments"]] == [
        ("R-001-1", "S-001", Decimal("30000.00")), ("R-001-2", "S-002", Decimal("12000.00"))]


def test_a_receipt_with_no_bill_reference_is_skipped():
    rows = parse_tally_xml(tally(receipt(bills=())))
    assert rows["payments"] == [] and "no bill reference" in rows["skipped"][0]["reason"]


# ================================================================ 7. Zoho Books API

TOKEN = "zoho-test-token-123"


class Api:
    """A scripted Zoho Books API: each request gets the next response; requests are recorded."""

    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def client(api, tokens=None, sleeps=None):
    tokens = tokens if tokens is not None else []

    def get_token(refresh):
        tokens.append(refresh)
        return TOKEN + ("-new" if refresh else "")

    return ZohoBooksClient("ORG1", get_token, transport=httpx.MockTransport(api),
                           sleep=(sleeps.append if sleeps is not None else lambda _s: None))


def ok(body):
    return httpx.Response(200, json=body)


def test_zoho_pages_are_followed_and_only_get_is_used():
    api = Api(ok({"invoices": [{"invoice_number": "INV-1"}], "page_context": {"has_more_page": True}}),
              ok({"invoices": [{"invoice_number": "INV-2"}], "page_context": {"has_more_page": False}}))
    rows = client(api).list_all("invoices")
    assert [r["invoice_number"] for r in rows] == ["INV-1", "INV-2"]
    assert {r.method for r in api.requests} == {"GET"}
    assert all(r.url.params["organization_id"] == "ORG1" for r in api.requests)


def test_zoho_rate_limit_waits_and_retries():
    sleeps = []
    api = Api(httpx.Response(429, headers={"Retry-After": "7"}), ok({"invoices": [{"invoice_number": "INV-1"}]}))
    assert len(client(api, sleeps=sleeps).list_all("invoices")) == 1 and sleeps == [7.0]


def test_zoho_rate_limit_that_never_clears_raises_a_plain_error():
    api = Api(*[httpx.Response(429, headers={"Retry-After": "999"}) for _ in range(4)])
    sleeps = []
    with pytest.raises(ZohoBooksError, match="rate limit"):
        client(api, sleeps=sleeps).list_all("invoices")
    assert sleeps == [60.0, 60.0, 60.0]   # waits are capped


def test_expired_zoho_token_is_refreshed_once():
    tokens = []
    api = Api(httpx.Response(401), ok({"invoices": [{"invoice_number": "INV-1"}]}))
    assert len(client(api, tokens=tokens).list_all("invoices")) == 1
    assert tokens == [False, True]
    assert api.requests[1].headers["Authorization"] == f"Zoho-oauthtoken {TOKEN}-new"


def test_zoho_token_refused_after_refresh_raises_without_leaking_it():
    api = Api(httpx.Response(401), httpx.Response(401))
    with pytest.raises(ZohoBooksError) as err:
        client(api).list_all("invoices")
    assert "Reconnect" in str(err.value) and TOKEN not in str(err.value)


@pytest.mark.parametrize("response", [httpx.Response(200, content=b""), ok({}), ok({"invoices": None}),
                                      ok({"invoices": []}), ok({"code": 0, "message": "success"}), ok([])])
def test_empty_zoho_payloads_give_an_empty_list(response):
    assert client(Api(response)).list_all("invoices") == []


def test_zoho_server_and_network_errors_are_retried():
    api = Api(httpx.Response(503), httpx.ConnectError("boom"), ok({"invoices": [{"invoice_number": "INV-1"}]}))
    assert len(client(api).list_all("invoices")) == 1


@pytest.mark.parametrize("response, message", [(httpx.Response(200, content=b"<html>"), "not JSON"),
                                               (httpx.Response(403), "HTTP 403")])
def test_bad_zoho_replies_raise_a_plain_error(response, message):
    with pytest.raises(ZohoBooksError, match=message):
        client(Api(response)).list_all("invoices")


def test_zoho_records_map_into_the_tables():
    invoices = [
        {"invoice_number": "INV-1", "customer_id": "Z1", "date": "2025-04-05", "status": "partially_paid",
         "total": 47200, "taxes": [{"tax_name": "CGST9", "tax_amount": 3600}, {"tax_name": "SGST9", "tax_amount": 3600}],
         "line_items": [{"name": "Steel Rod", "item_total": 40000, "purchase_rate": 700, "quantity": 40},
                        {"name": "Broken line"}]},
        {"invoice_number": "INV-2", "customer_id": "Z1", "date": "2025-04-06", "status": "void", "total": 100},
        {"invoice_number": "INV-3", "date": "2025-04-07", "total": "abc"},
    ]
    rows = map_invoices(invoices)
    assert [(i["invoice_id"], i["status"]) for i in rows["invoices"]] == [("INV-1", "Partially Paid"),
                                                                          ("INV-2", "Cancelled")]
    assert rows["invoices"][0]["cgst_amount"] == Decimal("3600.00")
    assert rows["invoices"][1]["cgst_amount"] is None                 # no tax split given: not 0
    assert rows["invoice_items"][0]["cost_amount"] == Decimal("28000.00")
    assert {s["record"] for s in rows["skipped"]} == {"INV-1 line 2", "INV-3"}
    pays = map_payments([{"payment_number": "P-1", "date": "2025-04-28",
                          "invoices": [{"invoice_id": "zid-1", "amount_applied": 30000}]},
                         {"payment_number": "P-2", "date": "2025-04-29", "invoices": []}],
                        invoice_numbers={"zid-1": "INV-1"})
    assert [(p["payment_id"], p["invoice_id"], p["payment_amount"]) for p in pays["payments"]] == [
        ("P-1", "INV-1", Decimal("30000.00"))]
    assert pays["skipped"][0]["reason"] == "not applied to any invoice"
