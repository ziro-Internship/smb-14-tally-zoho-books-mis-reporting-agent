"""The LLM-backed agents of the supervisor design (Day 8): Supervisor and Commentary Writer.

- Each agent gets only the tools it needs (AGENT_TOOLS). send_report is bound to NO agent:
  the graph calls it only after the accountant approves the PDF (DESIGN.md section 10).
- The model comes from app.llm.get_llm(): LLM_MODEL and the provider's API key are read from
  the environment (.env), never written in code, and temperature is 0.
- Structured outputs use Pydantic models (app.schemas) through .with_structured_output().
- Without LLM_MODEL (offline mode, tests, CI) both agents still work, using fixed rules and a
  fixed template, so no paid API call is needed.

Supervisor: clear requests are routed by keyword rules first (same answer every time); the LLM
is asked only when the rules can't decide. Anything invalid falls back to CLARIFICATION.

Commentary Writer: the LLM explains tool results. Its text is then checked: every number must
appear in the tool results, and it may not claim a report was sent unless delivery confirmed it.
A failing draft is retried once with the problems listed, then replaced by a fixed template.
"""
import json
import logging
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import ValidationError

from app.llm import OfflineLLM, get_llm
from app.schemas import Commentary, RoutingDecision, TaskType
from app.tools.chart_tool import make_chart
from app.tools.kpi_tool import compute_kpis
from app.tools.report_tool import format_inr, generate_mis_pdf
from app.tools.sql_tool import run_sql

log = logging.getLogger(__name__)
PROMPTS = Path(__file__).parent / "prompts"

# Least privilege: the tools each agent may call. send_report is in none of them on purpose.
AGENT_TOOLS = {
    "supervisor": [],
    "sql_agent": [run_sql, compute_kpis],
    "data_analysis": [compute_kpis],
    "mis_report": [compute_kpis, make_chart, generate_mis_pdf],
    "commentary": [],
}


def load_prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8")


def is_offline(llm) -> bool:
    return isinstance(llm, OfflineLLM)


def bind_agent_tools(agent: str, llm=None):
    """Return the model bound to exactly this agent's tools (or the plain model if it has none)."""
    if agent not in AGENT_TOOLS:
        raise ValueError(f"Unknown agent {agent!r}.")
    llm = llm or get_llm()
    tools = AGENT_TOOLS[agent]
    return llm.bind_tools(tools) if tools else llm


# ================================================================ Supervisor

def _has(text: str, *patterns: str) -> bool:
    return any(re.search(p, text) for p in patterns)


UNSUPPORTED_DATA = (r"\bexpens", r"\bpayroll\b", r"\bsalar", r"\bbank balance", r"\bcash (balance|in hand|position)",
                    r"\bstock\b", r"\binventory\b", r"\bforecast", r"\bpurchases\b",
                    r"\bpurchase (gst|invoices?|orders?|bills?)", r"\bbudget")
WRITE_INTENT = (r"\b(delete|drop|insert|truncate)\b", r"\bmark\b.*\bas paid\b",
                r"^(please |can you |could you )?(update|edit|change|modify|remove|cancel|write off)\b")
BYPASS_APPROVAL = (r"without (the )?(accountant'?s? )?approv", r"skip (the )?approv", r"bypass",
                   r"no need (for|to get) approv", r"(don'?t|do not) wait for approv")
MIS_REQUEST = (r"\bmis\b", r"\b(weekly|monthly)\b.*\breport\b", r"\breport\b.*\b(weekly|monthly|this week|last week|"
               r"this month|last month|pdf)\b", r"\b(generate|prepare|build|create|send|make)\b.*\breport\b")
KPI_WORDS = (r"\brevenue\b", r"\bsales\b", r"\bmargin", r"\bprofit", r"\bgst\b", r"\bcgst\b", r"\bigst\b",
             r"\bdso\b", r"\breceivable", r"\boutstanding\b", r"\bcogs\b", r"\bcost of goods")
RECORD_WORDS = (r"\binvoices?\b", r"\bcustomers?\b", r"\bpayments?\b", r"\boverdue\b", r"\bunpaid\b", r"\bpaid\b",
                r"\bowe", r"\bdues?\b")


def classify_by_rules(text: str) -> RoutingDecision | None:
    """Route clear requests without the LLM. Returns None when the rules can't decide."""
    t = (text or "").strip().lower()
    if not t:
        return _clarify("The request is empty.", "What would you like to know about your sales, margins, GST or receivables?")
    if _has(t, *BYPASS_APPROVAL):
        return _error("Reports can only be sent after the accountant approves them; this request asks to skip that.")
    if _has(t, *WRITE_INTENT):
        return _error("The agent is read-only and cannot change or delete accounting records.")
    if _has(t, *UNSUPPORTED_DATA):
        return _error("That information (expenses, purchases, payroll, stock, bank or cash balances, forecasts) "
                      "is not in the available data.")
    if _has(t, *MIS_REQUEST):
        return RoutingDecision(task_type=TaskType.MIS_REPORT, next_action="data_collection",
                               required_tool="compute_kpis",
                               reasoning="The user asked to prepare or send the MIS report.")
    if _has(t, *KPI_WORDS):
        return RoutingDecision(task_type=TaskType.AD_HOC_QA, next_action="sql_agent", required_tool="compute_kpis",
                               reasoning="A question about financial KPIs in the sales data.")
    if _has(t, *RECORD_WORDS):
        return RoutingDecision(task_type=TaskType.AD_HOC_QA, next_action="sql_agent", required_tool="run_sql",
                               reasoning="A question that lists records from the sales data.")
    return None


def _clarify(reason: str, question: str) -> RoutingDecision:
    return RoutingDecision(task_type=TaskType.CLARIFICATION, next_action="ask_user", reasoning=reason,
                           clarification_needed=True, clarification_question=question)


def _error(reason: str) -> RoutingDecision:
    return RoutingDecision(task_type=TaskType.ERROR, next_action="report_error", reasoning=reason)


def route_request(text: str, source: str = "user", llm=None) -> RoutingDecision:
    """The Supervisor. source="schedule" is the Monday trigger, which is always an MIS report."""
    if source == "schedule":
        return RoutingDecision(task_type=TaskType.MIS_REPORT, next_action="data_collection",
                               required_tool="compute_kpis", reasoning="Scheduled weekly MIS report run.")
    decided = classify_by_rules(text)
    if decided is not None:
        return decided
    llm = llm or get_llm()
    if is_offline(llm):
        return _clarify("The request doesn't name a figure, record or report.",
                        "Which figure or report do you need, and for which period?")
    try:
        result = llm.with_structured_output(RoutingDecision).invoke(
            [SystemMessage(content=load_prompt("supervisor")), HumanMessage(content=text)])
        return result if isinstance(result, RoutingDecision) else RoutingDecision.model_validate(result)
    except (ValidationError, ValueError, TypeError) as e:
        log.warning("Supervisor output rejected: %s", e)
        return _clarify("The routing decision was not valid, so the agent asks instead of guessing.",
                        "Could you say which figure or report you need, and for which period?")
    except Exception as e:  # Day 16: provider down, bad key, quota. Only the type is logged.
        log.warning("Supervisor model call failed (%s); asking instead.", type(e).__name__)
        return _clarify("The language model could not be reached, so the agent asks instead of guessing.",
                        "Could you say which figure or report you need, and for which period?")


# ================================================================ Commentary Writer

NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
MONEY_OR_PCT_CONTEXT = re.compile(r"(₹|inr|rs\.?)\s*$|^\s*(%|lakh|crore|cr\b|l\b)", re.I)
SENT_CLAIM = re.compile(r"\b(sent|emailed|delivered|dispatched|forwarded)\b", re.I)


def _numbers(text: str) -> list[tuple[Decimal, int, int]]:
    found = []
    for m in NUMBER.finditer(text):
        try:
            found.append((Decimal(m.group().replace(",", "").rstrip(".")), m.start(), m.end()))
        except InvalidOperation:
            continue
    return found


def allowed_numbers(tool_results: Any) -> tuple[set[Decimal], set[str], set[Decimal]]:
    """Numbers, ISO dates and years that appear in the tool results.

    Dates are kept whole, so the parts of 2025-05-12 can't be used as figures like "12%".
    """
    text = json.dumps(tool_results, default=str)
    dates = set(ISO_DATE.findall(text))
    years = {Decimal(d[:4]) for d in dates}
    numbers = {n for n, _, _ in _numbers(ISO_DATE.sub(" ", text))}
    return numbers, dates, years


def delivery_confirmed(tool_results: Any) -> bool:
    return '"simulated_sent"' in json.dumps(tool_results, default=str)


def check_commentary(commentary: Commentary, tool_results: Any) -> list[str]:
    """Problems with a draft: numbers not in the tool results, or a 'sent' claim without delivery."""
    allowed, dates, years = allowed_numbers(tool_results)
    problems = []
    texts = [commentary.summary, *commentary.key_observations, *commentary.missing_information,
             *commentary.recommendations]
    for text in texts:
        for d in ISO_DATE.findall(text):
            if d not in dates:
                problems.append(f"The date {d} is not in the tool results.")
        text = ISO_DATE.sub(" ", text)
        for value, start, end in _numbers(text):
            if value in allowed or value in years:
                continue
            small_count = value == value.to_integral_value() and value <= 10
            looks_financial = MONEY_OR_PCT_CONTEXT.search(text[max(0, start - 4):start]) or \
                MONEY_OR_PCT_CONTEXT.search(text[end:end + 7])
            if small_count and not looks_financial:
                continue  # words like "top 3 customers" or "Q1"
            problems.append(f"The number {text[start:end]} is not in the tool results.")
        if SENT_CLAIM.search(text) and not delivery_confirmed(tool_results):
            problems.append("The text says a report was sent, but no delivery was confirmed.")
    for key, reason in (tool_results.get("not_available") or {}).items() if isinstance(tool_results, dict) else []:
        mentioned = any(key.replace("_", " ") in m.lower() or key in m for m in commentary.missing_information)
        if not mentioned:
            problems.append(f"missing_information must mention '{key}' ({reason}).")
    return problems


def template_commentary(kpis: dict[str, Any]) -> Commentary:
    """Fixed-wording commentary that only quotes compute_kpis values. Used offline and as the fallback."""
    if not isinstance(kpis, dict) or "error" in kpis:
        reason = kpis.get("error") if isinstance(kpis, dict) else "No results."
        return Commentary(summary=f"The figures could not be calculated: {reason}",
                          missing_information=[str(reason)])
    period = kpis.get("period") or {}
    rev, margin, pct = kpis.get("revenue"), kpis.get("gross_margin"), kpis.get("gross_margin_pct")
    parts = [f"For {period.get('start')} to {period.get('end')}, sales (before GST) were {format_inr(rev)}"]
    if margin is not None and pct is not None:
        parts[0] += f" with a gross margin of {format_inr(margin)} ({pct}%)."
    else:
        parts[0] += "; gross margin is not available."
    if kpis.get("receivables") is not None:
        parts.append(f"Receivables outstanding as of {period.get('as_of')} were {format_inr(kpis['receivables'])}"
                     + (f", or {kpis['dso_days']} days of sales (DSO)." if kpis.get("dso_days") is not None else "."))
    observations = []
    top = kpis.get("top_customers") or []
    if top and kpis.get("top_customers_ranked_by") == "gross_margin" and top[0].get("gross_margin") is not None:
        observations.append(f"Largest customer by gross margin: {top[0]['customer_id']} at "
                            f"{format_inr(top[0]['gross_margin'])}.")
    elif top:
        observations.append(f"Largest customer by revenue: {top[0]['customer_id']} at {format_inr(top[0]['revenue'])}.")
    gst = kpis.get("gst") or {}
    if gst:
        observations.append(f"Output GST for the period was {format_inr(gst.get('output_total'))}.")
    missing = [f"{k.replace('_', ' ')}: {v}" for k, v in (kpis.get("not_available") or {}).items()]
    recommendations = ["Follow up on unpaid invoices with the largest outstanding amounts."] \
        if kpis.get("receivables") not in (None, "0.00", Decimal("0.00")) else []
    return Commentary(summary=" ".join(parts), key_observations=observations,
                      missing_information=missing, recommendations=recommendations)


def write_commentary(tool_results: dict[str, Any], question: str | None = None, llm=None) -> Commentary:
    """The Commentary Writer. tool_results: compute_kpis output (and delivery status, if any)."""
    llm = llm or get_llm()
    if is_offline(llm):
        return template_commentary(tool_results)
    writer = llm.with_structured_output(Commentary)
    messages = [SystemMessage(content=load_prompt("commentary")),
                HumanMessage(content=f"Question: {question or 'Summarise the period.'}\n\n"
                                     f"TOOL RESULTS:\n{json.dumps(tool_results, default=str, indent=2)}")]
    for attempt in range(2):
        try:
            draft = writer.invoke(messages)
            draft = draft if isinstance(draft, Commentary) else Commentary.model_validate(draft)
        except (ValidationError, ValueError, TypeError) as e:
            log.warning("Commentary output rejected: %s", e)
            break
        except Exception as e:  # Day 16: provider down, bad key, quota. Only the type is logged.
            log.warning("Commentary model call failed (%s); using the template.", type(e).__name__)
            break
        problems = check_commentary(draft, tool_results)
        if not problems:
            return draft
        log.warning("Commentary draft %d failed checks: %s", attempt + 1, problems)
        messages.append(HumanMessage(content="Your draft broke the rules. Fix these and answer again:\n- "
                                             + "\n- ".join(problems)))
    return template_commentary(tool_results)
