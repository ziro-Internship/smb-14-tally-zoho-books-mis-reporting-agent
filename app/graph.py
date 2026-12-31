"""The agent graph (Days 9-11): a supervisor that routes each request down one fixed path.

    START -> supervisor_node --AD_HOC_QA-----> ad_hoc_qa_node -> sql_node -> kpi_node -> commentary_node -> END
                             --MIS_REPORT----> sql_node -> kpi_node -> commentary_node -> mis_report_node
                                                -> approval_node -> PAUSE (interrupt_before send_report_node)
                                                   --approved--> send_report_node -> END
                                                   --rejected--> END (send_report_node never runs)
                             --CLARIFICATION-> END (asks the user a question)
                             --ERROR---------> END (explains what it can't do)
    Any node that fails sets error_message and goes to error_node -> END.
    Day 13: a query written by the SQL Agent that fails its checks or fails when run goes back to
    ad_hoc_qa_node (the SQL generator) with the error, at most 2 times, then to error_node.

The nodes themselves are in app/nodes.py. This file holds only the routing and the wiring.
send_report_node has exactly one way in: approval_node. The graph is compiled with
interrupt_before=["send_report_node"], so every run stops there. Only resume_approval (a person's
channel: the CLI or /approve) records a decision and continues the same thread_id. Resuming
without an "approved" decision sends nothing. The MemorySaver checkpointer makes the pause possible.
"""
from functools import partial
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from app.llm import get_llm
from app.nodes import (ad_hoc_qa_node, approval_node, commentary_node, error_node, kpi_node, mis_report_node,
                       send_report_node, sql_node, supervisor_node)
from app.state import AgentState
from app.tools.delivery_tool import record_decision


# ---------------------------------------------------------------- routing (conditional edges)

def after_supervisor(state: AgentState) -> str:
    """Questions go to planning, MIS reports straight to the data; clarification and errors already
    have their reply, so they end."""
    if state.get("error_message"):
        return "error_node"
    return {"AD_HOC_QA": "ad_hoc_qa_node", "MIS_REPORT": "sql_node"}.get(state.get("task_type"), END)


def after_ad_hoc_qa(state: AgentState) -> str:
    """A question with a plan fetches data; one that can't be planned gets an explanation. A generated
    query that failed its checks goes back to the SQL Agent (Day 13; the node stops after 2 retries)."""
    if state.get("error_message"):
        return "error_node"
    return "ad_hoc_qa_node" if state.get("sql_error") else "sql_node"


def after_sql(state: AgentState) -> str:
    """A failed query stops (no figures without data). Rows from the SQL Agent go straight to the
    answer; rows fetched for KPIs go to kpi_node, where Python does the maths."""
    if state.get("error_message"):
        return "error_node"
    if state.get("sql_error"):  # Day 13: the SQL Agent's query failed when run: back to it with the error
        return "ad_hoc_qa_node"
    return "commentary_node" if state["query_plan"]["kind"] == "rows" else "kpi_node"


def after_kpi(state: AgentState) -> str:
    return "error_node" if state.get("error_message") else "commentary_node"


def after_commentary(state: AgentState) -> str:
    """An MIS report goes on to the PDF and approval; a question's answer is complete."""
    return "mis_report_node" if state.get("task_type") == "MIS_REPORT" else END


def after_mis_report(state: AgentState) -> str:
    return "error_node" if state.get("error_message") else "approval_node"


def after_approval(state: AgentState) -> str:
    """The only way into send_report_node. The graph pauses before it runs (interrupt_before)."""
    return "error_node" if state.get("error_message") else "send_report_node"


# send_report_node routes itself with Command: "__end__" after sending or refusing. Resumed without a
# decision, it pauses itself with interrupt() and stays waiting; it never loops back on its own.


# ---------------------------------------------------------------- wiring

def build_graph(llm=None, checkpointer=None):
    llm = llm or get_llm()
    g = StateGraph(AgentState)
    g.add_node("supervisor_node", partial(supervisor_node, llm=llm))
    g.add_node("ad_hoc_qa_node", partial(ad_hoc_qa_node, llm=llm))
    g.add_node("sql_node", sql_node)
    g.add_node("kpi_node", kpi_node)
    g.add_node("commentary_node", partial(commentary_node, llm=llm))
    g.add_node("mis_report_node", mis_report_node)
    g.add_node("approval_node", approval_node)
    g.add_node("send_report_node", send_report_node)
    g.add_node("error_node", error_node)

    g.add_edge(START, "supervisor_node")
    g.add_conditional_edges("supervisor_node", after_supervisor, ["ad_hoc_qa_node", "sql_node", "error_node", END])
    g.add_conditional_edges("ad_hoc_qa_node", after_ad_hoc_qa, ["sql_node", "ad_hoc_qa_node", "error_node"])
    g.add_conditional_edges("sql_node", after_sql, ["kpi_node", "commentary_node", "ad_hoc_qa_node", "error_node"])
    g.add_conditional_edges("kpi_node", after_kpi, ["commentary_node", "error_node"])
    g.add_conditional_edges("commentary_node", after_commentary, ["mis_report_node", END])
    g.add_conditional_edges("mis_report_node", after_mis_report, ["approval_node", "error_node"])
    g.add_conditional_edges("approval_node", after_approval, ["send_report_node", "error_node"])
    g.add_edge("error_node", END)
    # Day 11 human-in-the-loop: every run stops before send_report_node, whatever the state says.
    return g.compile(checkpointer=checkpointer or MemorySaver(), interrupt_before=["send_report_node"])


# ---------------------------------------------------------------- the human side of the pause

def is_waiting_for_approval(graph, config: dict) -> bool:
    """True while this thread is paused before send_report_node."""
    return "send_report_node" in graph.get_state(config).next


def pending_review(graph, config: dict) -> dict[str, Any] | None:
    """What the accountant reviews before deciding: the PDF, recipient, KPIs exactly as compute_kpis
    returned them, charts and commentary. None if nothing is waiting in this thread."""
    if not is_waiting_for_approval(graph, config):
        return None
    values = graph.get_state(config).values
    kpis = values.get("kpi_data") or {}
    keys = ("period", "invoice_count", "revenue", "cogs", "gross_margin", "gross_margin_pct", "gst",
            "receivables", "dso_days", "top_customers", "not_available")
    return {"pdf_path": values.get("pdf_path"), "recipient": values.get("recipient"),
            "chart_paths": values.get("chart_paths") or [], "approval_status": values.get("approval_status"),
            "kpis": {k: kpis.get(k) for k in keys}, "commentary": values.get("commentary")}


def resume_approval(graph, config: dict, approve: bool, reviewer: str = "accountant", comment: str = ""):
    """A person's decision on the paused report, for the same thread_id. Used by /approve and the CLI.

    The decision is recorded in the approval record FIRST (record_decision checks the token, the
    reviewer, and that it wasn't decided already); only then does the graph move. Approved:
    send_report_node runs and checks again. Rejected: the run ends and send_report_node never runs.
    """
    if not isinstance(approve, bool):
        raise ValueError("approve must be True or False.")
    if not is_waiting_for_approval(graph, config):
        return graph.get_state(config).values
    token = graph.get_state(config).values.get("approval_token")
    decision = "approved" if approve else "rejected"
    record_decision(token, decision, reviewer, comment)
    if approve:
        graph.update_state(config, {"approval_status": "approved", "approved": True})
        return graph.invoke(None, config)
    graph.update_state(config, {"approval_status": "rejected", "approved": False, "pending_action": None,
                                "messages": [AIMessage(content="The accountant rejected the report. It was not sent.")]},
                       as_node="send_report_node")
    return graph.get_state(config).values


if __name__ == "__main__":
    from dotenv import load_dotenv

    from app.tracing import flush, run_config

    load_dotenv()
    graph = build_graph()
    config = run_config("cli", tags=["cli"])  # Day 15: traced in Langfuse when its keys are set
    print("Ask about sales, margin, GST, receivables or top customers, or ask for the MIS report (Ctrl+C to stop).")
    while True:
        out = graph.invoke({"messages": [HumanMessage(content=input("> "))]}, config)
        print(out["messages"][-1].content)
        if is_waiting_for_approval(graph, config):
            ok = input("Approve sending this report? (y/n) ").strip().lower() == "y"
            out = resume_approval(graph, config, ok, reviewer="cli user")
            print(out["messages"][-1].content)
        flush()
