"""The graph's nodes (Day 9). Each node takes AgentState and returns only the fields it changes.

The wiring (which node runs after which) is in app/graph.py. House rules kept here:
- Numbers come only from run_sql rows and calculate_kpis (Python, Decimal). The LLM (passed in as
  `llm`) only routes, plans SQL (checked again before it runs) and writes checked commentary.
- Answer figures and customer names are formatted by code from kpi_data and the customers table.
- send_report_node runs only after approval_node records a person's "approved"; the approval token
  is created by code and never shown to the LLM. The recipient comes from config/client.yaml.
- Day 17: everything about the client (name, recipient, approver, report frequency) comes from the
  client profile (app/client.py), never from code.
"""
import json
import logging
import uuid
from datetime import date
from typing import Any, Literal

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command, interrupt

from app.client import ClientConfigError, load_client
from app.agents import classify_by_rules, route_request, write_commentary
from app.planning import (MAX_SQL_RETRIES, PLAN_KEYS, PlanError, SqlPlanError, default_report_date, outside_data,
                          plan_follow_up, plan_mis_report, plan_question, plan_sql_with_llm, resolve_period)
from app.schemas import Commentary, TaskType
from app.state import AgentState
from app.tracing import traced
from app.tools.chart_tool import charts_for_kpis
from app.tools.delivery_tool import approval_status, request_approval, send_report
from app.tools.kpi_tool import KPIInputError, calculate_kpis, kpi_queries, to_json
from app.tools.report_tool import ReportInputError, build_mis_pdf, format_inr
from app.tools.sql_tool import MAX_ROWS, run_sql

log = logging.getLogger(__name__)
CUSTOMER_NAMES_SQL = "SELECT customer_id, customer_name FROM customers"


def load_client_config() -> dict[str, Any]:
    """The report settings of the active client profile (Day 17: MIS_CLIENT_CONFIG, else
    config/client.yaml). An unreadable profile gives {} here, so no report is sent to anyone."""
    try:
        config = load_client()
    except ClientConfigError as e:
        log.error("%s", e)
        return {}
    return {"client_id": config.client_id, "client_name": config.company_name,
            "report_recipient": config.report_recipient, "recipient_name": config.reporting.recipient_name,
            "approval_email": config.reporting.approval_email, "report_title": config.report_title,
            "mis_frequency": config.reporting.mis_frequency}


def _tool_messages(name: str, args: dict, result: str) -> list:
    """Record a tool run in the chat history (an AI tool call and its result), so it can be audited."""
    call_id = f"call_{uuid.uuid4().hex[:8]}"
    return [AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}]),
            ToolMessage(content=result, name=name, tool_call_id=call_id)]


def _last_user_text(state: AgentState) -> str:
    for message in reversed(state.get("messages") or []):
        if isinstance(message, HumanMessage):
            return str(message.content)
    return ""


def _report_date(state: AgentState) -> date:
    return date.fromisoformat(state["report_date"]) if state.get("report_date") else default_report_date()


# ---------------------------------------------------------------- answers written by code, not by the LLM

def _customer_line(rank: int, c: dict) -> str:
    name = c.get("customer_name") or "name not found"
    margin = (f"gross margin {format_inr(c['gross_margin'])} ({c['gross_margin_pct']}%)"
              if c.get("gross_margin") is not None else "gross margin not available")
    return f"{rank}. {name} ({c['customer_id']}): {margin}, sales {format_inr(c['revenue'])}"


def facts_answer(plan: dict, kpis: dict) -> str:
    """The figures part of an ad-hoc answer, formatted from compute_kpis output only."""
    label = plan["period"]["label"]
    if plan.get("intent") == "top_customers":
        ranked = "gross margin" if kpis.get("top_customers_ranked_by") == "gross_margin" else "sales"
        top = kpis.get("top_customers") or []
        if not top:
            reason = (kpis.get("not_available") or {}).get("top_customers") or "There were no sales in this period."
            return f"No customers to rank by {ranked} for {label}. {reason}"
        lines = [f"Top {len(top)} customers by {ranked}, {label}:"]
        lines += [_customer_line(i, c) for i, c in enumerate(top, 1)]
        if len(top) < plan.get("top_n", len(top)):
            lines.append(f"(Only {len(top)} customers had sales in this period.)")
        return "\n".join(lines)
    gst = kpis.get("gst") or {}
    rows = [("Sales (before GST)", format_inr(kpis.get("revenue"))),
            ("Cost of goods sold", format_inr(kpis.get("cogs"))),
            ("Gross margin", format_inr(kpis.get("gross_margin"))),
            ("Gross margin %", f"{kpis['gross_margin_pct']}%" if kpis.get("gross_margin_pct") is not None
             else "Not available"),
            ("Output GST", format_inr(gst.get("output_total")) if gst else "Not available"),
            (f"Receivables as of {kpis['period']['as_of']}", format_inr(kpis.get("receivables"))),
            ("DSO (days)", str(kpis["dso_days"]) if kpis.get("dso_days") is not None else "Not available")]
    who = f"{plan['customer_name']} ({plan['customer_id']}), " if plan.get("intent") == "customer_kpis" else ""
    return "\n".join([f"Key figures for {who}{label} ({kpis.get('invoice_count', 0)} invoices):",
                      *[f"- {k}: {v}" for k, v in rows]])


def rows_answer(plan: dict, rows: list[dict], truncated: bool) -> str:
    if not rows:
        return f"No matching records for {plan['period']['label']}."
    shown = rows[:20]
    columns = list(shown[0])
    lines = [" | ".join(columns)] + [" | ".join(str(r.get(c, "")) for c in columns) for r in shown]
    more = f"\n(Showing {len(shown)} of {len(rows)}{'+' if truncated else ''} rows.)" if len(rows) > len(shown) else ""
    return f"{plan.get('explanation') or 'Records found'}:\n" + "\n".join(lines) + more



# ---------------------------------------------------------------- nodes

def supervisor_node(state: AgentState, llm=None):
    source = state.get("source") or "user"
    if source == "schedule":
        text = f"{load_client_config().get('mis_frequency', 'weekly')} MIS report"
    else:
        text = _last_user_text(state)
    # The checkpointer keeps the thread's state between turns: clear the previous turn's work.
    fresh = {"user_query": text, "source": source, "query_plan": None, "sql_query": None,
             "sql_results": None, "kpi_data": None, "commentary": None, "chart_paths": [], "pdf_path": None,
             "approval_token": None, "approval_status": "not_required", "recipient": None, "delivery": None,
             "error_message": None, "pending_action": None, "approved": False, "sql_error": None, "retry_count": 0}
    # Day 10 memory: a short follow-up reuses this thread's last question plan (last_plan is kept
    # between turns by the checkpointer; other threads have their own). Refusals still win.
    follow = plan_follow_up(text, state.get("last_plan"), _report_date(state)) if source == "user" else None
    if follow is not None:
        rules = classify_by_rules(text)
        if rules is None or rules.task_type == TaskType.AD_HOC_QA:
            fresh.update(task_type=TaskType.AD_HOC_QA.value, next_action="sql_agent", query_plan=follow)
            return fresh
    decision = route_request(text, source, llm)
    fresh.update(task_type=decision.task_type.value, next_action=decision.next_action)
    if decision.task_type == TaskType.CLARIFICATION:
        fresh["messages"] = [AIMessage(content=decision.clarification_question
                                       or "Could you say which figure or report you need, and for which period?")]
    elif decision.task_type == TaskType.ERROR:
        fresh["messages"] = [AIMessage(content=f"I can't do that: {decision.reasoning}")]
    elif decision.task_type == TaskType.MIS_REPORT:
        try:
            fresh["query_plan"] = plan_mis_report(_report_date(state), "" if source == "schedule" else text)
        except (ValueError, OSError) as e:
            fresh["error_message"] = f"I couldn't work out the report period: {e}"
    return fresh


def _sql_failed(state: AgentState, problem: str, sql: str | None) -> dict[str, Any]:
    """Day 13: a generated query failed. Send it back to the SQL Agent with the problem, at most
    MAX_SQL_RETRIES times; after that, stop with a plain message (no figures)."""
    tries = state.get("retry_count") or 0
    log.warning("SQL Agent attempt %d failed: %s", tries + 1, problem)
    if tries < MAX_SQL_RETRIES:
        return {"sql_error": problem, "sql_query": sql, "retry_count": tries + 1, "query_plan": None}
    return {"sql_error": None, "sql_query": sql,
            "error_message": f"I couldn't build a safe query for that question after {tries + 1} attempts "
                             f"(last problem: {problem}). Please rephrase it."}


def ad_hoc_qa_node(state: AgentState, llm=None):
    """Plans the question. Also the SQL generator the retry loop returns to (Day 13)."""
    if state.get("query_plan") and not state.get("sql_error"):
        return {}  # already planned by supervisor_node as a follow-up question
    question, report_date = state["user_query"], _report_date(state)
    try:
        if state.get("sql_error"):  # a retry: show the SQL Agent its previous query and the problem
            plan = plan_sql_with_llm(question, resolve_period(question, report_date), llm,
                                     state.get("sql_query"), state["sql_error"])
        else:
            plan = plan_question(question, report_date, llm)
    except SqlPlanError as e:
        return _sql_failed(state, e.problem, e.sql)
    except PlanError as e:
        return {"error_message": str(e)}
    return {"query_plan": plan, "sql_error": None}


def sql_node(state: AgentState):
    """Fetch the rows with the run_sql tool (validated, read-only, row-limited)."""
    plan = state["query_plan"]
    if plan["kind"] == "rows":
        queries = plan["queries"]
    else:
        period = plan["period"]
        no_data = outside_data(period)  # Day 13: a period outside the books gets "no data", not zeros
        if no_data:
            if plan["kind"] == "mis":
                no_data += " So there is no report to build or approve."
            return {"error_message": no_data}
        queries = {**kpi_queries(period["start"], period["end"]), "customers": (CUSTOMER_NAMES_SQL, {})}
    results, messages = {}, []
    for name, (sql, params) in queries.items():
        raw = run_sql.invoke({"query": sql, "params": params})
        result = json.loads(raw)
        if "error" in result:
            recorded = _tool_messages("run_sql", {"query": sql, "params": params}, raw)
            if plan["kind"] == "rows":  # Day 13: the SQL Agent's own query failed: let it try again
                return {**_sql_failed(state, result["error"], sql), "messages": recorded}
            return {"error_message": f"The {name} query could not be run: {result['error']}",
                    "sql_query": sql, "messages": recorded}
        if result["truncated"] and plan["kind"] != "rows":
            return {"error_message": f"More than {MAX_ROWS} {name} rows; please ask about a shorter period."}
        results[name] = result["rows"]
        if plan["kind"] == "rows":
            results["_truncated"] = [{"truncated": result["truncated"]}]
        messages += _tool_messages("run_sql", {"query": sql, "params": params},
                                   f"{result['row_count']} rows" + (" (truncated)" if result["truncated"] else ""))
    return {"sql_results": results, "sql_query": sql, "messages": messages}


def kpi_node(state: AgentState):
    """compute_kpis' calculation (Python, Decimal) on the rows sql_node fetched."""
    plan, rows = state["query_plan"], state["sql_results"]
    period = plan["period"]
    args = {"period_start": period["start"], "period_end": period["end"],
            "top_n": plan.get("top_n", 5), "rank_by": plan.get("rank_by", "revenue")}
    invoices, items, payments = rows["invoices"], rows["invoice_items"], rows["payments"]
    if plan.get("intent") == "customer_kpis":  # Day 14: one customer's rows only, same calculation
        invoices = [r for r in invoices if r["customer_id"] == plan["customer_id"]]
        ids = {r["invoice_id"] for r in invoices}
        items = [r for r in items if r["invoice_id"] in ids]
        payments = [r for r in payments if r["invoice_id"] in ids]
        args["customer_id"] = plan["customer_id"]
    try:
        # Day 15: a "compute_kpis" span in the trace shows Python did the maths, on how many rows.
        calc_args = {k: v for k, v in args.items() if k != "customer_id"}
        span_inputs = {**args, "rows": {"invoices": len(invoices), "invoice_items": len(items),
                                        "payments": len(payments)}}
        kpis = json.loads(to_json(traced("compute_kpis", span_inputs,
                                         lambda: calculate_kpis(invoices, items, payments, **calc_args))))
    except KPIInputError as e:
        return {"error_message": f"The figures could not be calculated: {e}"}
    names = {r["customer_id"]: r["customer_name"] for r in rows.get("customers", [])}
    for c in kpis["top_customers"]:
        c["customer_name"] = names.get(c["customer_id"])  # from the customers table, never invented
    summary = {k: kpis[k] for k in ("invoice_count", "revenue", "gross_margin", "gross_margin_pct")}
    return {"kpi_data": kpis, "messages": _tool_messages("compute_kpis", args, json.dumps(summary))}


def commentary_node(state: AgentState, llm=None):
    plan = state["query_plan"]
    if plan["kind"] == "rows":
        rows = state["sql_results"]["rows"]
        truncated = state["sql_results"].get("_truncated", [{}])[0].get("truncated", False)
        return {"messages": [AIMessage(content=rows_answer(plan, rows, truncated))]}
    commentary = write_commentary(state["kpi_data"], state.get("user_query"), llm)
    update: dict[str, Any] = {"commentary": commentary.model_dump()}
    if state.get("task_type") == "AD_HOC_QA":
        notes = "\n".join(f"- {o}" for o in commentary.key_observations)
        missing = "\n".join(f"- {m}" for m in commentary.missing_information)
        text = facts_answer(plan, state["kpi_data"]) + f"\n\n{commentary.summary}"
        if plan.get("follow_up_of"):
            text = "Following up on your previous question.\n" + text
        text += f"\n{notes}" if notes else ""
        text += f"\n\nNot available:\n{missing}" if missing else ""
        update["messages"] = [AIMessage(content=text)]
        update["last_plan"] = {k: plan[k] for k in PLAN_KEYS if k in plan}
    return update


def mis_report_node(state: AgentState):
    """Charts and PDF from kpi_data, then register the PDF for the accountant's approval."""
    kpis, period = state["kpi_data"], state["query_plan"]["period"]
    client = load_client_config()
    recipient = client.get("report_recipient")
    if not recipient:
        return {"error_message": "No report recipient is set (report_recipient in config/client.yaml)."}
    try:
        span_inputs = {"period_start": period["start"], "period_end": period["end"]}
        charts = traced("make_chart", span_inputs, lambda: charts_for_kpis(kpis))
        summary = Commentary.model_validate(state["commentary"]).as_text() if state.get("commentary") else None
        pdf = traced("generate_mis_pdf", span_inputs,
                     lambda: build_mis_pdf(kpis, charts["paths"], summary,
                                           client_name=client.get("client_name", "Demo Client"),
                                           title=client.get("report_title", "Weekly MIS Report"),
                                           prepared_for=client.get("recipient_name"),
                                           client_id=client.get("client_id")))
        approval = request_approval(pdf["pdf_path"])
    except (ReportInputError, ValueError, OSError) as e:
        log.exception("MIS report could not be built")
        return {"error_message": f"The MIS report could not be built: {e}"}
    args = {"period_start": period["start"], "period_end": period["end"]}
    messages = _tool_messages("make_chart", args, json.dumps(charts))
    messages += _tool_messages("generate_mis_pdf", args, json.dumps({"pdf_path": pdf["pdf_path"]}))
    review = facts_answer({**state["query_plan"], "intent": "kpi_summary"}, kpis)  # figures by code, for review
    approver = f" ({client['approval_email']})" if client.get("approval_email") else ""
    messages.append(AIMessage(content=(
        f"The MIS report for {period['label']} is ready: {pdf['pdf_path']}\n"
        f"It needs the accountant's approval{approver} before it is sent to {recipient}. "
        "Nothing has been sent.\n\n"
        f"{review}")))
    return {"chart_paths": charts["paths"], "pdf_path": pdf["pdf_path"], "approval_token": approval["token"],
            "approval_status": "pending", "recipient": recipient, "messages": messages,
            "pending_action": {"name": "send_report", "args": {"pdf_path": pdf["pdf_path"], "recipient": recipient}}}


def approval_node(state: AgentState):
    """Prepare the report for the accountant's review. The graph is compiled with
    interrupt_before=["send_report_node"], so it PAUSES right after this node, with the PDF, KPIs,
    commentary and recipient saved in the checkpoint. Nothing here approves anything: the decision is
    recorded by a person's channel (resume_approval in graph.py, /approve in the API)."""
    if state.get("approval_status") != "pending" or not state.get("approval_token"):
        return {"error_message": "There is no report waiting for approval."}
    return {"pending_action": {"name": "send_report",
                               "args": {"pdf_path": state["pdf_path"], "recipient": state["recipient"]}}}


def send_report_node(state: AgentState) -> Command[Literal["send_report_node", "__end__"]]:
    """Runs only when the paused graph is resumed. Resuming is NOT approval: it sends only if the
    state says "approved" AND the approval record for this token says "approved" (and send_report
    then checks the token and the PDF hash a third time)."""
    status, token = state.get("approval_status"), state.get("approval_token")
    if status == "pending":
        # Resumed without a recorded decision. Pause again right here, so this can never loop or send,
        # even if the graph were compiled without interrupt_before. Whatever value a resume passes in
        # is ignored: only resume_approval() records a decision.
        interrupt({"waiting_for": "approval", "pdf_path": state.get("pdf_path"), "recipient": state.get("recipient"),
                   "how": "Record the decision with resume_approval() or POST /approve."})
        return Command(goto="send_report_node")  # still no decision: back to waiting
    if status != "approved" or not token or approval_status(token) != "approved":
        return Command(goto="__end__", update={"pending_action": None, "approved": False, "messages": [AIMessage(
            content="The report is not approved, so it was not sent.")]})
    raw = send_report.invoke({"pdf_path": state["pdf_path"], "recipient": state["recipient"],
                              "approval_token": token})
    delivery = json.loads(raw)
    if delivery["status"] == "simulated_sent":
        text = (f"Report sent to {delivery['recipient']} (simulated; no real email or message was sent). "
                f"Delivery id {delivery['delivery_id']}, approved by {delivery['approved_by']}.")
    else:
        text = f"The report was not sent: {delivery['reason']}"
    # The token is left out of the recorded arguments: it is never shown to the LLM.
    messages = _tool_messages("send_report", {"pdf_path": state["pdf_path"], "recipient": state["recipient"]}, raw)
    return Command(goto="__end__", update={"delivery": delivery, "approval_token": None, "pending_action": None,
                                           "messages": [*messages, AIMessage(content=text)]})


def error_node(state: AgentState):
    return {"messages": [AIMessage(content=state.get("error_message") or "Something went wrong.")]}
