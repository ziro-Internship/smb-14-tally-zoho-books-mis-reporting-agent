"""The agent graph (Day 9): a supervisor that routes each request down one fixed path.

    START -> supervisor_node --AD_HOC_QA-----> ad_hoc_qa_node -> sql_node -> kpi_node -> commentary_node -> END
                             --MIS_REPORT----> sql_node -> kpi_node -> commentary_node -> mis_report_node
                                                -> approval_node (PAUSES: interrupt) --approved--> send_report_node -> END
                                                                                     --rejected--> END
                             --CLARIFICATION-> END (asks the user a question)
                             --ERROR---------> END (explains what it can't do)
    Any node that fails sets error_message and goes to error_node -> END.

The nodes themselves are in app/nodes.py. This file holds only the routing and the wiring.
send_report_node has exactly one way in: approval_node, after a person resumes the graph with
{"decision": "approved"} (see resume_approval). The MemorySaver checkpointer makes the pause possible.
"""
from functools import partial

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from app.llm import get_llm
from app.nodes import (ad_hoc_qa_node, approval_node, commentary_node, error_node, kpi_node, mis_report_node,
                       send_report_node, sql_node, supervisor_node)
from app.state import AgentState


# ---------------------------------------------------------------- routing (conditional edges)

def after_supervisor(state: AgentState) -> str:
    """Questions go to planning, MIS reports straight to the data; clarification and errors already
    have their reply, so they end."""
    if state.get("error_message"):
        return "error_node"
    return {"AD_HOC_QA": "ad_hoc_qa_node", "MIS_REPORT": "sql_node"}.get(state.get("task_type"), END)


def after_ad_hoc_qa(state: AgentState) -> str:
    """A question with a plan fetches data; one that can't be planned gets an explanation."""
    return "error_node" if state.get("error_message") else "sql_node"


def after_sql(state: AgentState) -> str:
    """A failed query stops (no figures without data). Rows from the SQL Agent go straight to the
    answer; rows fetched for KPIs go to kpi_node, where Python does the maths."""
    if state.get("error_message"):
        return "error_node"
    return "commentary_node" if state["query_plan"]["kind"] == "rows" else "kpi_node"


def after_kpi(state: AgentState) -> str:
    return "error_node" if state.get("error_message") else "commentary_node"


def after_commentary(state: AgentState) -> str:
    """An MIS report goes on to the PDF and approval; a question's answer is complete."""
    return "mis_report_node" if state.get("task_type") == "MIS_REPORT" else END


def after_mis_report(state: AgentState) -> str:
    return "error_node" if state.get("error_message") else "approval_node"


# approval_node routes itself with Command: "send_report_node" (approved), "__end__" (rejected),
# or back to "approval_node" (unclear answer: keep waiting). It is the only way into send_report_node.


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
    g.add_conditional_edges("ad_hoc_qa_node", after_ad_hoc_qa, ["sql_node", "error_node"])
    g.add_conditional_edges("sql_node", after_sql, ["kpi_node", "commentary_node", "error_node"])
    g.add_conditional_edges("kpi_node", after_kpi, ["commentary_node", "error_node"])
    g.add_conditional_edges("commentary_node", after_commentary, ["mis_report_node", END])
    g.add_conditional_edges("mis_report_node", after_mis_report, ["approval_node", "error_node"])
    g.add_edge("send_report_node", END)
    g.add_edge("error_node", END)
    return g.compile(checkpointer=checkpointer or MemorySaver())


def resume_approval(graph, config: dict, approve: bool, reviewer: str = "accountant", comment: str = ""):
    """Give the paused graph the accountant's decision. Used by the API and the CLI."""
    decision = {"decision": "approved" if approve else "rejected", "reviewer": reviewer, "comment": comment}
    return graph.invoke(Command(resume=decision), config)


def is_waiting_for_approval(graph, config: dict) -> bool:
    return any(task.interrupts for task in graph.get_state(config).tasks)


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    graph = build_graph()
    config = {"configurable": {"thread_id": "cli"}}
    print("Ask about sales, margin, GST, receivables or top customers, or ask for the MIS report (Ctrl+C to stop).")
    while True:
        out = graph.invoke({"messages": [HumanMessage(content=input("> "))]}, config)
        print(out["messages"][-1].content)
        if is_waiting_for_approval(graph, config):
            ok = input("Approve sending this report? (y/n) ").strip().lower() == "y"
            out = resume_approval(graph, config, ok, reviewer="cli user")
            print(out["messages"][-1].content)
