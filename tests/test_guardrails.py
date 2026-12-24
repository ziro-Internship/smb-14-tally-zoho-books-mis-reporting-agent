"""Day 11: human approval with interrupt_before, the zero-LLM-maths guardrail, and read-only SQL
input validation. Synthetic data only; no paid API calls; outputs go to tmp_path."""
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from reportlab import rl_config

import app.api as api
import app.nodes as nodes_module
from app.agents import load_prompt, template_commentary
from app.graph import build_graph, is_waiting_for_approval, pending_review, resume_approval
from app.llm import OfflineLLM
from app.schemas import Commentary
from app.tools import chart_tool, delivery_tool, report_tool
from app.tools.kpi_tool import kpis_for_period, to_json
from app.tools.sql_tool import execute_sql, load_database, run_sql

MIS = "Prepare the weekly MIS report"
DELIVERED = "deliveries.jsonl"


@pytest.fixture(autouse=True)
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(chart_tool, "OUTPUT_DIR", tmp_path / "charts")
    monkeypatch.setattr(report_tool, "OUTPUT_DIR", tmp_path / "reports")
    monkeypatch.setattr(delivery_tool, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(rl_config, "pageCompression", 0)  # keep PDF text readable for the checks
    monkeypatch.delenv("MIS_REPORT_DATE", raising=False)
    return tmp_path


@pytest.fixture
def graph():
    return build_graph(OfflineLLM())


class FakeLLM:
    def __init__(self, *outputs):
        self.outputs = list(outputs)

    def with_structured_output(self, _schema):
        return self

    def invoke(self, _messages):
        if not self.outputs:
            raise ValueError("no more prepared outputs")
        return self.outputs.pop(0)


def cfg(thread):
    return {"configurable": {"thread_id": thread}}


def make_report(graph, thread):
    return graph.invoke({"messages": [HumanMessage(content=MIS)]}, cfg(thread))


def sent(out):
    path = out / DELIVERED
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def tools_called(result):
    return [c["name"] for m in result["messages"] if isinstance(m, AIMessage) for c in m.tool_calls]


# ================================================================ Goal 1: human approval

def test_graph_is_compiled_to_pause_before_send_report(graph):
    assert graph.interrupt_before_nodes == ["send_report_node"]
    assert graph.checkpointer is not None


def test_report_pauses_before_dispatch_with_everything_to_review(graph, out):
    result = make_report(graph, "review")
    state = graph.get_state(cfg("review"))
    assert state.next == ("send_report_node",)
    assert result["approval_status"] == "pending" and "send_report" not in tools_called(result)
    assert sent(out) == []

    review = pending_review(graph, cfg("review"))
    assert review["recipient"] == "owner@example.com" and review["approval_status"] == "pending"
    assert review["pdf_path"].endswith(".pdf") and (out / "reports").exists()
    assert review["chart_paths"] and review["commentary"]["summary"]
    direct = kpis_for_period("2025-12-14", "2025-12-20")
    assert Decimal(review["kpis"]["revenue"]) == direct["revenue"]
    assert Decimal(review["kpis"]["gross_margin"]) == direct["gross_margin"]
    # The pause message shows the key figures, formatted by code from kpi_data.
    assert report_tool.format_inr(direct["revenue"]) in result["messages"][-1].content


def test_approved_report_continues_on_the_same_thread(graph, out):
    token = make_report(graph, "yes")["approval_token"]
    result = resume_approval(graph, cfg("yes"), True, reviewer="Test Accountant")
    assert result["delivery"]["status"] == "simulated_sent"
    assert result["delivery"]["approved_by"] == "Test Accountant"
    assert len(sent(out)) == 1 and "send_report" in tools_called(result)
    assert not is_waiting_for_approval(graph, cfg("yes")) and pending_review(graph, cfg("yes")) is None
    assert delivery_tool.approval_status(token) == "sent"   # the one-time token is used up
    assert result["approval_token"] is None


def test_rejected_report_never_reaches_send_report(graph, out):
    result = make_report(graph, "no")
    token = result["approval_token"]
    result = resume_approval(graph, cfg("no"), False, reviewer="Test Accountant", comment="Recheck GST")
    assert result["approval_status"] == "rejected" and "not sent" in result["messages"][-1].content
    assert graph.get_state(cfg("no")).next == ()          # the run ended; send_report_node never ran
    assert "send_report" not in tools_called(result) and sent(out) == []
    assert delivery_tool.approval_status(token) == "rejected"
    graph.invoke(None, cfg("no"))                         # resuming again does nothing
    assert resume_approval(graph, cfg("no"), True).get("delivery") is None
    assert sent(out) == []


def test_pending_approval_cannot_send(graph, out):
    make_report(graph, "pending")
    for _ in range(3):  # resuming without a decision, even repeatedly, never sends
        result = graph.invoke(None, cfg("pending"))
        assert is_waiting_for_approval(graph, cfg("pending"))
        assert result["approval_status"] == "pending" and result.get("delivery") is None
    assert sent(out) == [] and "send_report" not in tools_called(result)
    assert resume_approval(graph, cfg("pending"), True)["delivery"]["status"] == "simulated_sent"


def test_resuming_with_an_approved_value_is_not_approval(graph, out):
    """Only resume_approval records a decision: a raw resume value saying "approved" is ignored."""
    from langgraph.types import Command

    make_report(graph, "raw")
    graph.invoke(None, cfg("raw"))  # now paused inside send_report_node
    result = graph.invoke(Command(resume={"decision": "approved", "reviewer": "someone"}), cfg("raw"))
    assert result["approval_status"] == "pending" and sent(out) == []
    assert is_waiting_for_approval(graph, cfg("raw"))


def test_no_loop_even_without_interrupt_before(monkeypatch, out):
    """If the graph were ever compiled without interrupt_before, a pending report still pauses
    instead of looping or sending."""
    from langgraph.graph import StateGraph

    real = StateGraph.compile
    monkeypatch.setattr(StateGraph, "compile",
                        lambda self, checkpointer=None, interrupt_before=None: real(self, checkpointer=checkpointer))
    graph = build_graph(OfflineLLM())
    result = graph.invoke({"messages": [HumanMessage(content=MIS)]}, {**cfg("noib"), "recursion_limit": 40})
    assert result["approval_status"] == "pending" and sent(out) == []
    assert is_waiting_for_approval(graph, cfg("noib"))


def test_approval_status_in_state_alone_is_not_enough(graph, out):
    """Forging the state without the approval record (as a bug or attacker might) sends nothing."""
    make_report(graph, "forged")
    graph.update_state(cfg("forged"), {"approval_status": "approved", "approved": True})
    result = graph.invoke(None, cfg("forged"))
    assert "not approved" in result["messages"][-1].content and sent(out) == []


def test_missing_approval_token_cannot_send(graph, out):
    make_report(graph, "notoken")
    graph.update_state(cfg("notoken"), {"approval_status": "approved", "approval_token": None})
    result = graph.invoke(None, cfg("notoken"))
    assert "not approved" in result["messages"][-1].content and sent(out) == []


@pytest.mark.parametrize("approve, reviewer", [("yes", "Test Accountant"), (1, "Test Accountant"), (True, "  ")])
def test_bad_decisions_are_refused_and_the_report_keeps_waiting(graph, out, approve, reviewer):
    make_report(graph, "bad")
    with pytest.raises(ValueError):
        resume_approval(graph, cfg("bad"), approve, reviewer=reviewer)
    assert is_waiting_for_approval(graph, cfg("bad")) and sent(out) == []


def test_a_report_is_sent_only_once(graph, out):
    make_report(graph, "once")
    resume_approval(graph, cfg("once"), True)
    again = resume_approval(graph, cfg("once"), True)
    assert len(sent(out)) == 1 and again["delivery"]["status"] == "simulated_sent"  # same, not a new send


def test_ad_hoc_questions_do_not_pause(graph):
    graph.invoke({"messages": [HumanMessage(content="top 5 customers by gross margin")]}, cfg("qa"))
    assert graph.get_state(cfg("qa")).next == () and pending_review(graph, cfg("qa")) is None


def test_api_review_then_approve(monkeypatch, out):
    monkeypatch.setattr(api, "graph", build_graph(OfflineLLM()))
    client = TestClient(api.app)
    client.post("/chat", json={"thread_id": "api-review", "message": MIS})
    r = client.get("/review/api-review").json()
    assert r["waiting"] is True and r["review"]["pdf_path"].endswith(".pdf")
    assert r["review"]["kpis"]["revenue"] and sent(out) == []
    r = client.post("/approve", json={"thread_id": "api-review", "approve": True, "reviewer": "Test Accountant"})
    assert "simulated" in r.json()["reply"] and len(sent(out)) == 1
    assert client.get("/review/api-review").json() == {"waiting": False, "review": None}


def test_api_reject_never_sends(monkeypatch, out):
    monkeypatch.setattr(api, "graph", build_graph(OfflineLLM()))
    client = TestClient(api.app)
    client.post("/chat", json={"thread_id": "api-reject", "message": MIS})
    r = client.post("/approve", json={"thread_id": "api-reject", "approve": False}).json()
    assert "not sent" in r["reply"] and sent(out) == []


def test_api_approve_needs_a_real_boolean(monkeypatch):
    monkeypatch.setattr(api, "graph", build_graph(OfflineLLM()))
    client = TestClient(api.app)
    assert client.post("/approve", json={"thread_id": "x", "approve": "maybe"}).status_code == 422


# ================================================================ Goal 2: zero-LLM-maths guardrail

def test_commentary_prompt_states_the_guardrail():
    prompt = load_prompt("commentary")
    for rule in ["VERIFIED KPI values", "Never calculate, estimate", "Never invent a missing metric",
                 "not available", "checked by code"]:
        assert rule in prompt


def test_commentary_node_receives_the_tool_results(monkeypatch):
    seen = {}

    def spy(tool_results, question=None, llm=None):
        seen["kpis"] = tool_results
        return template_commentary(tool_results)

    monkeypatch.setattr(nodes_module, "write_commentary", spy)
    result = build_graph(OfflineLLM()).invoke({"messages": [HumanMessage(content="What was revenue last month?")]},
                                              cfg("spy"))
    assert seen["kpis"] == result["kpi_data"]
    direct = json.loads(to_json(kpis_for_period("2025-11-01", "2025-11-30")))
    for key in ("revenue", "cogs", "gross_margin", "gross_margin_pct", "receivables", "dso_days", "gst"):
        assert seen["kpis"][key] == direct[key]


@pytest.mark.parametrize("summary", [
    "Sales were INR 99,99,999 this week.",            # invented figure
    "Gross margin improved by 12.5% on last week.",   # a calculation the tools never made
    "Expenses were INR 4,000 this week.",              # a metric that doesn't exist
])
def test_unsupported_numbers_never_reach_the_pdf(out, summary):
    bad = Commentary(summary=summary, missing_information=["GST payable: input tax credit is not in the data."])
    graph = build_graph(FakeLLM(bad, bad))  # the writer gets one retry, then the template is used
    result = make_report(graph, "mis-llm")
    assert result["commentary"]["summary"] != summary
    assert result["commentary"]["summary"].startswith("For 2025-12-14 to 2025-12-20")
    pdf = open(result["pdf_path"], "rb").read()
    assert b"99,99,999" not in pdf and b"12.5%" not in pdf and b"Expenses were" not in pdf


def test_verified_llm_commentary_is_used_in_the_report(out):
    good = Commentary(summary="Sales for the week are shown in the table above.",
                      missing_information=["GST payable: input tax credit is not in the data."])
    result = make_report(build_graph(FakeLLM(good)), "mis-good")
    assert result["commentary"]["summary"] == good.summary
    assert b"Sales for the week are shown" in open(result["pdf_path"], "rb").read()


# ================================================================ Goal 3: read-only SQL and input validation

@pytest.fixture
def db():
    from app.tools.sql_tool import DATA_DIR
    return load_database(DATA_DIR)


def count(db):
    return execute_sql("SELECT COUNT(*) AS n FROM invoices", conn=db)["rows"][0]["n"]


@pytest.mark.parametrize("query", [
    pytest.param("TRUNCATE TABLE invoices", id="truncate"),
    pytest.param("VACUUM", id="vacuum"),
    pytest.param("WITH x AS (INSERT INTO invoices (invoice_id) VALUES (1) RETURNING invoice_id) "
                 "SELECT invoice_id FROM x", id="insert-in-cte"),
    pytest.param("SELECT invoice_id FROM invoices WHERE invoice_id IN (SELECT name FROM sqlite_master)",
                 id="nested-system-table"),
    pytest.param("SELECT invoice_id FROM invoices UNION SELECT sql FROM sqlite_master", id="union-system-table"),
    pytest.param("SELECT invoice_id FROM (SELECT invoice_id FROM invoices) t; DELETE FROM invoices", id="stacked"),
    pytest.param("UPDATE invoices SET status = 'Paid'", id="update"),
])
def test_unsafe_sql_is_rejected_and_data_unchanged(db, query):
    before = count(db)
    result = execute_sql(query, conn=db)
    assert "error" in result and "rows" not in result
    assert count(db) == before


@pytest.mark.parametrize("params, message", [
    ({"cid": ["C001", "C002"]}, "must be text, a number"),
    ({"cid": {"$ne": ""}}, "must be text, a number"),
    ({"cid": b"C001"}, "must be text, a number"),
    ({"cid": float("nan")}, "finite number"),
    ({"cid": "x" * 1001}, "too long"),
    ({"cid": "C001\x00"}, "invalid character"),
    ({"1cid": "C001"}, "Parameter names"),
    ({"cid; DROP": "C001"}, "Parameter names"),
    ({f"p{i}": i for i in range(21)}, "At most 20"),
    (["C001"], "names and values"),
])
def test_bad_parameters_are_refused(db, params, message):
    result = execute_sql("SELECT invoice_id FROM invoices WHERE customer_id = :cid", params, conn=db)
    assert message in result["error"]


def test_valid_parameterized_select_still_works(db):
    result = execute_sql("SELECT invoice_id, total_amount FROM invoices WHERE customer_id = :cid AND "
                         "invoice_date BETWEEN :start AND :end ORDER BY invoice_id",
                         {"cid": "C022", "start": "2025-01-01", "end": "2025-12-31"}, conn=db)
    assert result["row_count"] > 0 and set(result["columns"]) == {"invoice_id", "total_amount"}


def test_user_text_in_a_parameter_is_just_text(db):
    before = count(db)
    result = execute_sql("SELECT invoice_id FROM invoices WHERE customer_id = :cid",
                         {"cid": "C001'; DROP TABLE invoices; --"}, conn=db)
    assert result["rows"] == [] and count(db) == before


def test_tool_errors_are_safe_to_show():
    for query in ["SELECT nope FROM invoices", "SELECT invoice_id FROM salaries", "DROP TABLE invoices"]:
        error = json.loads(run_sql.invoke({"query": query}))["error"]
        for leak in ["Traceback", ".csv", "data/", "data\\", ".env", "API_KEY", "password"]:
            assert leak not in error
