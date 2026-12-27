"""The agent's state: everything the graph remembers while it works (Day 9).

Extends the template's AgentState (messages, pending_action, approved are kept, so the API keeps
working). Each node reads what it needs and returns only the fields it changes. Field meanings are
in DESIGN.md section 3. Money in kpi_data and sql_results is kept as strings or as the database
returned it; the graph never turns it into floats.
"""
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages

TaskTypeName = Literal["AD_HOC_QA", "MIS_REPORT", "CLARIFICATION", "ERROR"]
ApprovalStatus = Literal["not_required", "pending", "approved", "rejected"]


class AgentState(TypedDict, total=False):
    # Kept from the template
    # Chat history. add_messages appends new messages instead of replacing the list.
    messages: Annotated[list[BaseMessage], add_messages]
    # A risky action waiting for a human "yes" (here: send_report, shown by /chat while paused).
    pending_action: dict[str, Any] | None
    # True once a human approved the pending action. approval_status is the source of truth.
    approved: bool

    # Request and routing (supervisor_node)
    user_query: str                          # the question, or "weekly MIS report" for a scheduled run
    source: Literal["user", "schedule"]      # "schedule" = the Monday trigger
    report_date: str | None                  # YYYY-MM-DD the period words ("this month") are measured from
    task_type: TaskTypeName | None
    next_action: str | None                  # sql_agent, data_collection, ask_user or report_error

    # Data (ad_hoc_qa_node plans, sql_node runs, kpi_node calculates)
    query_plan: dict[str, Any] | None        # what to fetch and how to answer: kind, period, top_n, rank_by
    sql_query: str | None                    # the last SQL run (validated SELECT with :named parameters)
    sql_results: dict[str, list[dict[str, Any]]] | None   # rows returned by run_sql, per query name
    sql_error: str | None                    # Day 13: why the SQL Agent's last query failed (sent back to it)
    retry_count: int                         # Day 13: corrections asked for this turn (max 2)
    kpi_data: dict[str, Any] | None          # compute_kpis output (money as strings)
    commentary: dict[str, Any] | None        # the Commentary Writer's structured output

    # Conversation memory (Day 10). NOT cleared between turns: the checkpointer keeps it per thread_id,
    # so a follow-up ("what about last month?") reuses the last answered question's plan.
    last_plan: dict[str, Any] | None

    # Report (mis_report_node)
    chart_paths: list[str]
    pdf_path: str | None
    approval_token: str | None               # one-time token for this PDF; never shown to the LLM

    # Approval and delivery (approval_node, send_report_node)
    approval_status: ApprovalStatus
    recipient: str | None                    # from config/client.yaml, never from the LLM
    delivery: dict[str, Any] | None          # send_report's result

    # Errors: set by any node; the graph then stops with a plain-English message and no numbers
    error_message: str | None
