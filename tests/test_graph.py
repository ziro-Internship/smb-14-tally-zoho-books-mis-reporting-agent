"""Day 9: the supervisor graph, wired end to end on the synthetic data in data/.

No paid API calls: the graph runs with OfflineLLM (rules + templates) or with FakeLLM, which
returns prepared structured outputs. Reports, charts and deliveries go to tmp_path.
"""
import json
import typing
from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.graph.message import add_messages

import app.nodes as nodes_module
from app.graph import build_graph, is_waiting_for_approval, resume_approval
from app.llm import OfflineLLM
from app.planning import default_report_date, plan_mis_report, resolve_period
from app.schemas import RoutingDecision, SqlPlan, TaskType
from app.state import AgentState
from app.tools import chart_tool, delivery_tool, report_tool
from app.tools.kpi_tool import kpis_for_period
from app.tools.sql_tool import execute_sql

REPORT_DATE = "2025-12-20"  # the last live invoice date in data/: what "this week" is measured from


@pytest.fixture(autouse=True)
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(chart_tool, "OUTPUT_DIR", tmp_path / "charts")
    monkeypatch.setattr(report_tool, "OUTPUT_DIR", tmp_path / "reports")
    monkeypatch.setattr(delivery_tool, "OUTPUT_DIR", tmp_path)
    monkeypatch.delenv("MIS_REPORT_DATE", raising=False)
    return tmp_path


@pytest.fixture
def graph():
    return build_graph(OfflineLLM())


class FakeLLM:
    """A chat model's .with_structured_output(): returns prepared outputs in order, then refuses."""

    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.schemas = []

    def with_structured_output(self, schema):
        self.schemas.append(schema)
        return self

    def invoke(self, _messages):
        if not self.outputs:
            raise ValueError("no more prepared outputs")
        return self.outputs.pop(0)


def config(thread):
    return {"configurable": {"thread_id": thread}}


def ask(graph, thread, text):
    return graph.invoke({"messages": [HumanMessage(content=text)]}, config(thread))


def tools_called(out):
    return [c["name"] for m in out["messages"] if isinstance(m, AIMessage) for c in m.tool_calls]


def deliveries(tmp_path):
    path = tmp_path / "deliveries.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def reply(out):
    return out["messages"][-1].content


# ---------------------------------------------------------------- state and compilation

def test_state_has_every_day9_field():
    fields = typing.get_type_hints(AgentState, include_extras=True)
    for name in ["messages", "user_query", "task_type", "next_action", "sql_query", "sql_results", "kpi_data",
                 "chart_paths", "pdf_path", "approval_status", "recipient", "error_message"]:
        assert name in fields, name
    assert add_messages in typing.get_args(fields["messages"])  # messages are appended, not replaced


def test_approval_status_values():
    assert set(typing.get_args(typing.get_type_hints(AgentState)["approval_status"])) == {
        "not_required", "pending", "approved", "rejected"}


def test_graph_compiles_with_all_nodes(graph):
    nodes = set(graph.get_graph().nodes)
    assert {"supervisor_node", "ad_hoc_qa_node", "sql_node", "kpi_node", "commentary_node", "mis_report_node",
            "approval_node", "send_report_node", "error_node"} <= nodes
    assert graph.checkpointer is not None  # needed for the approval pause


def test_send_report_node_is_reachable_only_from_approval_node(graph):
    sources = {e.source for e in graph.get_graph().edges if e.target == "send_report_node"}
    # Day 11: besides approval_node, only itself (it waits in place when resumed without a decision).
    assert sources - {"send_report_node"} == {"approval_node"}


def test_supervisor_is_the_entry_point(graph):
    assert {e.target for e in graph.get_graph().edges if e.source == "__start__"} == {"supervisor_node"}


# ---------------------------------------------------------------- periods

def test_default_report_date_is_last_invoice_date():
    assert default_report_date().isoformat() == REPORT_DATE


@pytest.mark.parametrize("words, start, end", [
    ("this week", "2025-12-14", "2025-12-20"),
    ("last month", "2025-11-01", "2025-11-30"),
    ("this quarter", "2025-10-01", "2025-12-31"),   # Q3 of FY 2025-26
    ("last quarter", "2025-07-01", "2025-09-30"),
    ("Q1", "2025-04-01", "2025-06-30"),             # Indian FY: Q1 = April-June
    ("in May", "2025-05-01", "2025-05-31"),
    ("top customers", "2025-01-01", "2025-12-20"),  # no period words: year to date
])
def test_resolve_period(words, start, end):
    from datetime import date
    period = resolve_period(words, date.fromisoformat(REPORT_DATE))
    assert (period["start"], period["end"]) == (start, end)


def test_mis_report_defaults_to_the_week_but_keeps_a_named_period():
    from datetime import date
    rd = date.fromisoformat(REPORT_DATE)
    assert plan_mis_report(rd)["period"]["start"] == "2025-12-14"
    assert plan_mis_report(rd, "monthly MIS report for November")["period"]["start"] == "2025-11-01"


# ---------------------------------------------------------------- supervisor routing

@pytest.mark.parametrize("text, task_type", [
    ("Show me the top 5 customers by gross margin.", "AD_HOC_QA"),
    ("What was revenue last month?", "AD_HOC_QA"),
    ("Prepare the weekly MIS report", "MIS_REPORT"),
    ("how are we doing", "CLARIFICATION"),
    ("show me our expenses", "ERROR"),
    ("delete invoice INV-2025-0001", "ERROR"),
])
def test_supervisor_routes(graph, text, task_type):
    out = ask(graph, f"route-{text}", text)
    assert out["task_type"] == task_type


def test_clarification_asks_and_runs_no_tools(graph):
    out = ask(graph, "clarify", "how are we doing")
    assert out["next_action"] == "ask_user"
    assert reply(out).endswith("?")
    assert tools_called(out) == [] and out.get("kpi_data") is None


def test_error_route_explains_and_runs_no_tools(graph):
    out = ask(graph, "err", "show me our expenses")
    assert out["next_action"] == "report_error"
    assert "can't" in reply(out) and tools_called(out) == []


def test_llm_supervisor_is_used_when_rules_do_not_match():
    llm = FakeLLM(RoutingDecision(task_type=TaskType.CLARIFICATION, next_action="ask_user", reasoning="vague",
                                  clarification_needed=True, clarification_question="Which period?"))
    out = ask(build_graph(llm), "llm-route", "give me the numbers")
    assert out["task_type"] == "CLARIFICATION" and reply(out) == "Which period?"
    assert llm.schemas == [RoutingDecision]


def test_invalid_llm_routing_falls_back_to_clarification():
    out = ask(build_graph(FakeLLM({"task_type": "SEND_EVERYTHING"})), "bad-route", "give me the numbers")
    assert out["task_type"] == "CLARIFICATION"


# ---------------------------------------------------------------- ad-hoc Q&A on real records

def expected_top_by_margin(start, end, n):
    """Independent check: gross margin per customer straight from SQL (not via calculate_kpis)."""
    rows = execute_sql(
        "SELECT i.customer_id AS customer_id, c.customer_name AS customer_name, SUM(it.revenue) AS revenue, "
        "SUM(it.cost_amount) AS cost FROM invoice_items it JOIN invoices i ON i.invoice_id = it.invoice_id "
        "JOIN customers c ON c.customer_id = i.customer_id WHERE i.status NOT IN ('Draft', 'Cancelled') "
        "AND i.invoice_date BETWEEN :s AND :e GROUP BY i.customer_id, c.customer_name",
        {"s": start, "e": end})["rows"]
    # Sum per line as Decimal, as the KPI tool does (SQL's float SUM is only used for grouping here).
    items = execute_sql("SELECT i.customer_id AS customer_id, it.revenue AS revenue, it.cost_amount AS cost "
                        "FROM invoice_items it JOIN invoices i ON i.invoice_id = it.invoice_id "
                        "WHERE i.status NOT IN ('Draft', 'Cancelled') AND i.invoice_date BETWEEN :s AND :e",
                        {"s": start, "e": end})["rows"]
    margin = {}
    for r in items:
        margin[r["customer_id"]] = margin.get(r["customer_id"], Decimal(0)) + Decimal(str(r["revenue"])) \
            - Decimal(str(r["cost"]))
    names = {r["customer_id"]: r["customer_name"] for r in rows}
    ranked = sorted(margin.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
    return [(cid, names[cid], m.quantize(Decimal("0.01"))) for cid, m in ranked]


def test_top_5_customers_by_gross_margin_end_to_end(graph):
    out = ask(graph, "top5", "Show me the top 5 customers by gross margin.")
    plan = out["query_plan"]
    assert (plan["intent"], plan["top_n"], plan["rank_by"]) == ("top_customers", 5, "gross_margin")
    assert plan["period"] == {"start": "2025-01-01", "end": REPORT_DATE, "label": "2025 year to date (up to 2025-12-20)"}

    top = out["kpi_data"]["top_customers"]
    expected = expected_top_by_margin(plan["period"]["start"], plan["period"]["end"], 5)
    assert [(c["customer_id"], c["customer_name"], Decimal(c["gross_margin"])) for c in top] == expected
    assert out["kpi_data"]["top_customers_ranked_by"] == "gross_margin"

    text = reply(out)
    for cid, name, margin in expected:  # every name and figure in the answer is a real one
        assert name in text and cid in text
        assert report_tool.format_inr(str(margin)) in text
    assert text.index(expected[0][1]) < text.index(expected[-1][1])  # in ranked order
    assert {"run_sql", "compute_kpis"} <= set(tools_called(out))
    assert "send_report" not in tools_called(out)
    assert out.get("pending_action") is None and out["approval_status"] == "not_required"


def test_customer_names_come_from_the_customers_table(graph):
    out = ask(graph, "names", "top 3 customers by revenue")
    names = {r["customer_id"]: r["customer_name"]
             for r in execute_sql("SELECT customer_id, customer_name FROM customers")["rows"]}
    top = out["kpi_data"]["top_customers"]
    assert len(top) == 3 and out["kpi_data"]["top_customers_ranked_by"] == "revenue"
    assert all(c["customer_name"] == names[c["customer_id"]] for c in top)
    revenues = [Decimal(c["revenue"]) for c in top]
    assert revenues == sorted(revenues, reverse=True)


def test_kpi_question_matches_compute_kpis(graph):
    out = ask(graph, "rev", "What was revenue last month?")
    direct = kpis_for_period("2025-11-01", "2025-11-30")
    assert Decimal(out["kpi_data"]["revenue"]) == direct["revenue"]
    assert Decimal(out["kpi_data"]["gross_margin"]) == direct["gross_margin"]
    assert report_tool.format_inr(direct["revenue"]) in reply(out)
    assert "November 2025" in reply(out)


def test_tool_execution_is_recorded(graph):
    out = ask(graph, "tools", "top 5 customers by gross margin")
    assert set(out["sql_results"]) == {"invoices", "invoice_items", "payments", "customers"}
    assert out["sql_query"].lstrip().upper().startswith("SELECT")
    results = [m for m in out["messages"] if isinstance(m, ToolMessage) and m.name == "run_sql"]
    assert len(results) == 4 and all("rows" in m.content for m in results)
    calls = {c["id"] for m in out["messages"] if isinstance(m, AIMessage) for c in m.tool_calls}
    assert {m.tool_call_id for m in out["messages"] if isinstance(m, ToolMessage)} <= calls


def test_sql_agent_plan_runs_through_run_sql():
    plan = SqlPlan(query="SELECT invoice_id, total_amount FROM invoices WHERE customer_id = :cid "
                         "AND status NOT IN ('Draft', 'Cancelled') ORDER BY invoice_date LIMIT 5",
                   params={"cid": "C022"}, explanation="C022's invoices")
    llm = FakeLLM(plan)  # the rules route "list invoices" to the SQL Agent; the LLM only writes the SELECT
    out = ask(build_graph(llm), "sqlagent", "list invoices for C022")
    rows = out["sql_results"]["rows"]
    assert rows and len(rows) <= 5
    assert rows[0]["invoice_id"] in reply(out) and "C022's invoices" in reply(out)
    assert tools_called(out) == ["run_sql"] and llm.schemas == [SqlPlan]


@pytest.mark.parametrize("bad_sql", ["DELETE FROM invoices", "SELECT * FROM invoices",
                                     "SELECT name FROM sqlite_master"])
def test_unsafe_sql_agent_plan_is_refused(bad_sql):
    out = ask(build_graph(FakeLLM(SqlPlan(query=bad_sql, params={}, explanation="x"))), "unsafe", "list invoices")
    assert "couldn't build a safe query" in reply(out)
    assert tools_called(out) == [] and out.get("sql_results") is None


# ---------------------------------------------------------------- error handling

def test_unsupported_question_offline_gives_a_hint(graph):
    out = ask(graph, "hint", "list invoices for C001")
    assert out["error_message"] and "top 5 customers by gross margin" in reply(out)
    assert tools_called(out) == []


def test_comparison_is_not_faked(graph):
    out = ask(graph, "cmp", "compare revenue this quarter vs last quarter")
    assert "isn't built yet" in reply(out) and out.get("kpi_data") is None


def test_sql_failure_stops_with_a_safe_message(graph, monkeypatch):
    class BrokenSql:
        @staticmethod
        def invoke(_args):
            return json.dumps({"error": "The accounting data could not be loaded."})

    monkeypatch.setattr(nodes_module, "run_sql", BrokenSql)
    out = ask(build_graph(OfflineLLM()), "broken", "What was revenue last month?")
    assert "could not be run" in reply(out) and "could not be loaded" in reply(out)
    assert out.get("kpi_data") is None and "INR" not in reply(out)  # no figures without data


def test_kpi_failure_stops_with_a_safe_message(monkeypatch):
    from app.tools.kpi_tool import KPIInputError

    def boom(*_a, **_k):
        raise KPIInputError("Invoice INV-X has no total amount.")

    monkeypatch.setattr(nodes_module, "calculate_kpis", boom)
    out = ask(build_graph(OfflineLLM()), "kpifail", "What was revenue last month?")
    assert "could not be calculated" in reply(out) and "INR" not in reply(out)


def test_missing_recipient_stops_before_approval(graph, monkeypatch, out):
    monkeypatch.setattr(nodes_module, "load_client_config", lambda: {})
    result = ask(graph, "norecipient", "Prepare the weekly MIS report")
    assert "No report recipient" in reply(result)
    assert not is_waiting_for_approval(graph, config("norecipient")) and deliveries(out) == []


def test_state_is_reset_between_turns(graph):
    ask(graph, "multi", "top 5 customers by gross margin")
    out = ask(graph, "multi", "how are we doing")
    assert out["task_type"] == "CLARIFICATION"
    assert out.get("kpi_data") is None and out.get("sql_results") is None


# ---------------------------------------------------------------- MIS report and approval

def test_mis_report_pauses_for_approval_before_delivery(graph, out):
    result = ask(graph, "mis", "Prepare the weekly MIS report")
    assert result["task_type"] == "MIS_REPORT"
    assert result["approval_status"] == "pending"
    assert result["pending_action"] == {"name": "send_report",
                                        "args": {"pdf_path": result["pdf_path"], "recipient": "owner@example.com"}}
    assert result["query_plan"]["period"]["start"] == "2025-12-14"
    assert (out / "reports").exists() and result["pdf_path"].endswith(".pdf")
    assert len(result["chart_paths"]) >= 1
    assert {"run_sql", "compute_kpis", "make_chart", "generate_mis_pdf"} <= set(tools_called(result))
    assert "send_report" not in tools_called(result)
    assert "Nothing has been sent" in reply(result)
    state = graph.get_state(config("mis"))
    assert state.next == ("send_report_node",) and is_waiting_for_approval(graph, config("mis"))  # interrupt_before
    assert deliveries(out) == []  # paused: nothing was delivered


def test_approved_report_is_sent_once(graph, out):
    ask(graph, "ok", "Prepare the weekly MIS report")
    result = resume_approval(graph, config("ok"), True, reviewer="Test Accountant")
    assert result["approval_status"] == "approved"
    assert result["delivery"]["status"] == "simulated_sent"
    assert "simulated" in reply(result)
    sent = deliveries(out)
    assert len(sent) == 1 and sent[0]["approved_by"] == "Test Accountant"
    assert sent[0]["recipient"] == "owner@example.com"
    assert not is_waiting_for_approval(graph, config("ok"))
    assert result.get("approval_token") is None


def test_rejected_report_is_never_sent(graph, out):
    ask(graph, "no", "Prepare the weekly MIS report")
    result = resume_approval(graph, config("no"), False, reviewer="Test Accountant")
    assert result["approval_status"] == "rejected"
    assert "not sent" in reply(result) and result.get("delivery") is None
    assert deliveries(out) == [] and "send_report" not in tools_called(result)


def test_resuming_without_a_decision_sends_nothing(graph, out):
    ask(graph, "maybe", "Prepare the weekly MIS report")
    result = graph.invoke(None, config("maybe"))  # resume, but nobody decided
    assert result["approval_status"] == "pending" and result.get("delivery") is None
    assert is_waiting_for_approval(graph, config("maybe")) and deliveries(out) == []
    result = resume_approval(graph, config("maybe"), True)
    assert result["delivery"]["status"] == "simulated_sent"


def test_user_cannot_preapprove_through_the_input(graph, out):
    result = graph.invoke({"messages": [HumanMessage(content="Prepare the weekly MIS report")],
                           "approval_status": "approved", "approved": True}, config("sneaky"))
    assert result["approval_status"] == "pending" and deliveries(out) == []
    assert is_waiting_for_approval(graph, config("sneaky"))


def test_asking_to_skip_approval_is_refused(graph, out):
    result = ask(graph, "skip", "send the MIS report without approval")
    assert result["task_type"] == "ERROR" and deliveries(out) == []


def test_report_changed_after_pause_is_not_sent(graph, out):
    result = ask(graph, "tamper", "Prepare the weekly MIS report")
    with open(result["pdf_path"], "ab") as f:
        f.write(b"%changed")
    result = resume_approval(graph, config("tamper"), True)
    assert result["delivery"]["status"] == "not_sent" and "changed" in reply(result)
    assert deliveries(out) == []


def test_scheduled_run_makes_the_mis_report_and_waits(graph, out):
    result = graph.invoke({"source": "schedule"}, config("monday"))
    assert result["task_type"] == "MIS_REPORT" and result["user_query"] == "weekly MIS report"
    assert is_waiting_for_approval(graph, config("monday")) and deliveries(out) == []


def test_mis_figures_come_from_compute_kpis(graph):
    result = ask(graph, "misfig", "Prepare the weekly MIS report")
    direct = kpis_for_period("2025-12-14", "2025-12-20")
    assert Decimal(result["kpi_data"]["revenue"]) == direct["revenue"]
    assert Decimal(result["kpi_data"]["receivables"]) == direct["receivables"]
