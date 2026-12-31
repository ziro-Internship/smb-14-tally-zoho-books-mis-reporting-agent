"""Planning for the graph (Day 9): which period a question means, and which rows to fetch.

All of this is plain Python with fixed rules, so the same question always gets the same plan:
- Period words ("this month", "Q2", "last week") are measured from a REPORT DATE, never from
  today's clock. The default report date is the latest invoice date in the data (the synthetic
  books end in December 2025), overridable with MIS_REPORT_DATE or state["report_date"].
- Quarters follow the client's financial year (financial_year_start in the client profile, Day 17);
  the default is the Indian financial year, Q1 = April-June.
- A question a fixed template covers gets a template plan. Otherwise, with a real LLM, the SQL
  Agent writes one SELECT (checked again by run_sql); offline, the agent says it can't answer yet.
"""
import calendar
import logging
import os
import re
from datetime import date, timedelta
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import ValidationError
from sqlglot import exp, parse_one

from app.agents import is_offline, load_prompt
from app.schemas import SqlPlan
from app.tools.sql_tool import UnsafeQueryError, execute_sql, validate_sql

log = logging.getLogger(__name__)

MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
MONTHS.update({name.lower(): i for i, name in enumerate(calendar.month_abbr) if name})


class PlanError(ValueError):
    """The question can't be turned into a plan. Message is safe to show."""


class SqlPlanError(PlanError):
    """Day 13: the SQL Agent's query was not usable. Carries the problem and the rejected SQL, so the
    graph can send them back to the SQL Agent for a corrected query (at most MAX_SQL_RETRIES times)."""

    def __init__(self, problem: str, sql: str | None = None):
        super().__init__(problem)
        self.problem, self.sql = problem, sql


MAX_SQL_RETRIES = 2  # Day 13: one first attempt plus at most two corrections


# ---------------------------------------------------------------- dates and periods

def default_report_date() -> date:
    """MIS_REPORT_DATE if set, else the latest live invoice date in the data, else today."""
    if os.getenv("MIS_REPORT_DATE"):
        return date.fromisoformat(os.environ["MIS_REPORT_DATE"])
    result = execute_sql("SELECT MAX(invoice_date) AS last_date FROM invoices "
                         "WHERE status NOT IN ('Draft', 'Cancelled')")
    last = (result.get("rows") or [{}])[0].get("last_date")
    return date.fromisoformat(last) if last else date.today()


def data_coverage() -> tuple[date, date] | None:
    """Day 13: first and last live invoice dates in the data, or None if there are no invoices."""
    result = execute_sql("SELECT MIN(invoice_date) AS first, MAX(invoice_date) AS last FROM invoices "
                         "WHERE status NOT IN ('Draft', 'Cancelled')")
    row = (result.get("rows") or [{}])[0]
    if not row.get("first"):
        return None
    return date.fromisoformat(row["first"]), date.fromisoformat(row["last"])


def outside_data(period: dict[str, str]) -> str | None:
    """Day 13: a plain "no data" message when the period lies wholly outside the data, else None.
    A period inside the data with no sales is a real zero and is answered normally."""
    coverage = data_coverage()
    start, end = date.fromisoformat(period["start"]), date.fromisoformat(period["end"])
    if coverage is None:
        return "There are no sales invoices in the data yet, so there are no figures to show."
    first, last = coverage
    if end < first or start > last:
        return (f"There is no data for {period['label']}: the books cover {first.isoformat()} to {last.isoformat()}. "
                f"Try a period inside that range, e.g. \"What was revenue last month?\"")
    return None


def _month(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def _fy_start_month() -> int:
    from app.client import load_client
    return load_client().fy_start_month


def _fy_quarter(d: date, offset: int = 0, start_month: int | None = None) -> tuple[date, date]:
    """Financial-year quarter containing d (Q1 starts in the client's FY start month; April by default).
    offset=-1 is the quarter before."""
    start_month = start_month or _fy_start_month()
    months = d.year * 12 + (d.month - 1)                       # months since year 0
    first = months - (d.month - start_month) % 3 + offset * 3   # first month of the quarter
    start_year, start_month = divmod(first, 12)
    end_year, end_month = divmod(first + 2, 12)
    return date(start_year, start_month + 1, 1), _month(end_year, end_month + 1)[1]


def resolve_period(text: str, report_date: date) -> dict[str, str]:
    """Turn period words into {"start", "end", "label"}. Default: the year to date."""
    t = (text or "").lower()
    rd = report_date

    def out(start: date, end: date, label: str) -> dict[str, str]:
        return {"start": start.isoformat(), "end": end.isoformat(), "label": label}

    if re.search(r"\b(last|previous|prior) week\b", t):
        return out(rd - timedelta(days=13), rd - timedelta(days=7), "the previous 7 days")
    if re.search(r"\b(this|current) week\b|\bweekly\b|\blast 7 days\b|\bpast week\b", t):
        return out(rd - timedelta(days=6), rd, f"the week ending {rd.isoformat()}")
    if re.search(r"\b(last|previous|prior) month\b", t):
        first = rd.replace(day=1) - timedelta(days=1)
        return out(*_month(first.year, first.month), first.strftime("%B %Y"))
    if re.search(r"\b(this|current) month\b", t):
        return out(*_month(rd.year, rd.month), rd.strftime("%B %Y"))
    if re.search(r"\b(last|previous|prior) quarter\b", t):
        start, end = _fy_quarter(rd, -1)
        return out(start, end, f"the previous quarter ({start.isoformat()} to {end.isoformat()})")
    if re.search(r"\b(this|current) quarter\b|\bquarterly\b", t):
        start, end = _fy_quarter(rd)
        return out(start, end, f"this quarter ({start.isoformat()} to {end.isoformat()})")
    # Day 13: a year in the question is used, never silently replaced by the report year.
    year_match = re.search(r"\b(20\d{2})\b", t)
    year = int(year_match.group(1)) if year_match else None
    q = re.search(r"\bq([1-4])\b", t)
    if q:
        # "Q1 2024" = Q1 of FY 2024-25 (April-June 2024 for an April year); without a year, the report
        # date's FY. A January financial year is just the calendar year.
        fy_month = _fy_start_month()
        fy_start_year = year if year else (rd.year if rd.month >= fy_month else rd.year - 1)
        start, end = _fy_quarter(date(fy_start_year, fy_month, 1), int(q.group(1)) - 1, fy_month)
        fy_label = str(fy_start_year) if fy_month == 1 else f"{fy_start_year}-{str(fy_start_year + 1)[2:]}"
        return out(start, end, f"Q{q.group(1)} FY {fy_label}")
    for name, number in MONTHS.items():
        if re.search(rf"\b{name}\b", t) and not (name == "may" and re.search(r"\bmay (i|we|you)\b", t)):
            y = year or rd.year
            return out(*_month(y, number), date(y, number, 1).strftime("%B %Y"))
    if year and year != rd.year:
        return out(date(year, 1, 1), date(year, 12, 31), f"calendar year {year}")
    if re.search(r"\bmonthly\b", t):  # after month names: "monthly report for November" = November
        return out(*_month(rd.year, rd.month), rd.strftime("%B %Y"))
    return out(date(rd.year, 1, 1), rd, f"{rd.year} year to date (up to {rd.isoformat()})")


# ---------------------------------------------------------------- plans

TOP_CUSTOMERS = re.compile(r"\btop\s*(\d+)?\s*customers?\b|\b(which|what|who)\b.*\bcustomers?\b.*\b"
                           r"(highest|most|best|largest|biggest|top)\b|\b(highest|most|best|largest|biggest)\b.*"
                           r"\bcustomers?\b")
KPI_SUMMARY = re.compile(r"\b(revenue|sales|margin|profit|gst|cgst|sgst|igst|dso|receivables?|outstanding|cogs|"
                         r"cost of goods)\b")
COMPARE = re.compile(r"\bcompare\b|\bcomparison\b|\bvs\.?\b|\bversus\b|\bgrowth\b|\bchange (in|from)\b")
NOT_BUILT = {
    "compare": "Comparing two periods isn't built yet (period change is planned in DESIGN.md section 11). "
               "Ask about one period at a time, e.g. \"What was revenue in Q2?\"",
    "ageing": "Overdue invoices and ageing buckets aren't built yet. Ask about total receivables instead, "
              "e.g. \"How much is outstanding?\"",
}


# ---------------------------------------------------------------- customers named in a question (Day 14)

CUSTOMER_ID = re.compile(r"\b[cC]\d{3}\b")
NAME_FILLER = {"pvt", "ltd", "private", "limited", "llp", "co", "company", "and", "the"}
AMOUNT_WORDS = re.compile(r"\b(revenue|sales|margin|profit|gst|cgst|sgst|igst|dso|receivables?|outstanding|cogs|"
                          r"owes?|owed|owing|dues?|how much|business|bought|purchased)\b")
# A name the user gives that we then fail to find: "customer Ravi Textiles", "does Ravi Textiles owe"
ASKED_NAME = re.compile(r"\bcustomer\s+(?:named\s+|called\s+)?([A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*)*)"
                        r"|\bdoes\s+([A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*)*)\s+owe\b")


def _core_words(name: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", name.lower()) if w not in NAME_FILLER]


def find_customer(question: str) -> dict[str, Any] | None:
    """Which customer a question names, looked up in the customers table (never guessed).
    Returns {"status": "found", "customer_id", "customer_name"}, {"status": "missing", "asked"},
    {"status": "ambiguous", "names"}, or None when the question names no customer."""
    rows = execute_sql("SELECT customer_id, customer_name FROM customers").get("rows") or []
    by_id = {r["customer_id"].upper(): r for r in rows}
    asked_id = CUSTOMER_ID.search(question or "")
    if asked_id:
        row = by_id.get(asked_id.group(0).upper())
        return ({"status": "found", **row} if row else {"status": "missing", "asked": asked_id.group(0).upper()})
    words = set(re.findall(r"[a-z0-9]+", (question or "").lower()))
    scored = [(len(core), r) for r in rows if (core := _core_words(r["customer_name"])) and set(core) <= words]
    if scored:
        best = max(n for n, _ in scored)
        hits = [r for n, r in scored if n == best]
        if len(hits) == 1:
            return {"status": "found", **hits[0]}
        return {"status": "ambiguous", "names": sorted(f"{r['customer_name']} ({r['customer_id']})" for r in hits)}
    named = ASKED_NAME.search(question or "")
    if named:
        return {"status": "missing", "asked": (named.group(1) or named.group(2)).strip(" .?!")}
    return None


def plan_question(question: str, report_date: date, llm=None) -> dict[str, Any]:
    """Plan for an AD_HOC_QA question. kind = "kpi" (fixed template), "rows" (SQL Agent) or raises PlanError."""
    t = (question or "").lower()
    period = resolve_period(t, report_date)
    if COMPARE.search(t):
        raise PlanError(NOT_BUILT["compare"])
    customer = find_customer(question)
    if customer and customer["status"] == "missing":
        raise PlanError(f"There is no customer {customer['asked']} in the books, so there are no figures for it. "
                        "Name a customer by ID (e.g. C022) or by name, or try \"Show me the top 5 customers by "
                        "gross margin.\"")
    if customer and customer["status"] == "ambiguous":
        raise PlanError("More than one customer matches: " + "; ".join(customer["names"]) + ". Which one do you mean?")
    if customer and AMOUNT_WORDS.search(t):
        return {"kind": "kpi", "intent": "customer_kpis", "period": period, "top_n": 5, "rank_by": "revenue",
                "customer_id": customer["customer_id"], "customer_name": customer["customer_name"]}
    top = TOP_CUSTOMERS.search(t)
    if top:
        number = re.search(r"\btop\s*(\d+)\b", t)
        top_n = max(1, min(int(number.group(1)), 50)) if number else 5
        rank_by = "gross_margin" if re.search(r"\bmargin|\bprofit", t) else "revenue"
        return {"kind": "kpi", "intent": "top_customers", "period": period, "top_n": top_n, "rank_by": rank_by}
    if re.search(r"\boverdue\b|\bageing\b|\baging\b|\bpast due\b", t) and is_offline(llm):
        raise PlanError(NOT_BUILT["ageing"])
    if KPI_SUMMARY.search(t):
        return {"kind": "kpi", "intent": "kpi_summary", "period": period, "top_n": 5, "rank_by": "revenue"}
    if llm is None or is_offline(llm):
        raise PlanError("I can answer questions about sales, gross margin, GST, receivables, DSO and top "
                        "customers for a period. Try \"Show me the top 5 customers by gross margin.\"")
    return plan_sql_with_llm(question, period, llm)


def plan_sql_with_llm(question: str, period: dict[str, str], llm, previous_sql: str | None = None,
                      previous_error: str | None = None) -> dict[str, Any]:
    """The SQL Agent: the LLM writes one SELECT (structured output), checked before it's accepted.
    On a retry it is shown its previous query and what was wrong with it. Raises SqlPlanError."""
    prompt = f"Question: {question}\nPeriod: {period['start']} to {period['end']}"
    if previous_error:
        prompt += (f"\n\nYour previous query did not work.\nPrevious query: {previous_sql or '(none)'}\n"
                   f"Problem: {previous_error}\nWrite a corrected query that follows all the rules.")
    query = None
    try:
        plan = llm.with_structured_output(SqlPlan).invoke([SystemMessage(content=load_prompt("sql_agent")),
                                                           HumanMessage(content=prompt)])
        plan = plan if isinstance(plan, SqlPlan) else SqlPlan.model_validate(plan)
        query = plan.query
        validate_sql(query)
        if any(isinstance(node, exp.Star) for node in parse_one(query, read="sqlite").walk()):
            raise UnsafeQueryError("The SQL Agent must name its columns (no SELECT *).")
    except (ValidationError, UnsafeQueryError, ValueError, TypeError) as e:
        problem = str(e) if isinstance(e, UnsafeQueryError) else "The answer was not a valid query plan."
        raise SqlPlanError(problem, query) from None
    except Exception as e:  # Day 16: provider down, bad key, quota. Only the type is logged.
        log.warning("SQL Agent model call failed (%s).", type(e).__name__)
        raise SqlPlanError("The language model could not be reached.", query) from None
    return {"kind": "rows", "intent": "sql_agent", "period": period, "queries": {"rows": (plan.query, plan.params)},
            "explanation": plan.explanation}


def plan_mis_report(report_date: date, text: str = "", frequency: str | None = None) -> dict[str, Any]:
    """The MIS report covers the 7 days ending on the report date (DESIGN.md section 8), or the report
    date's month for a client with mis_frequency: monthly (Day 17), unless the request names a period
    ("monthly MIS report for November")."""
    if frequency is None:
        from app.client import load_client
        frequency = load_client().reporting.mis_frequency
    asked = resolve_period(text, report_date)
    no_period_words = asked == resolve_period("", report_date)
    default = "this month" if frequency == "monthly" else "this week"
    period = resolve_period(default, report_date) if no_period_words else asked
    return {"kind": "mis", "intent": "weekly_mis", "period": period, "top_n": 5, "rank_by": "revenue"}


# ---------------------------------------------------------------- follow-up questions (Day 10 memory)

PLAN_KEYS = ("kind", "intent", "period", "top_n", "rank_by", "customer_id", "customer_name")
FOLLOW_UP = re.compile(r"^\s*(and|what about|how about|same (for|but)|now|also|then|ok(ay)?)\b")
RANK_BY_REVENUE = re.compile(r"\b(by|on)\s+(revenue|sales)\b")
RANK_BY_MARGIN = re.compile(r"\b(by|on)\s+(gross\s+)?(margin|profit)\b")
TOP_N = re.compile(r"\btop\s*(\d+)\b")
OTHER_KPI = re.compile(r"\b(gst|cgst|sgst|igst|dso|receivables?|outstanding|cogs|cost of goods)\b")


def plan_follow_up(question: str, previous: dict[str, Any] | None, report_date: date) -> dict[str, Any] | None:
    """A short follow-up ("what about last month?", "and by revenue?", "top 10?") reuses the thread's
    previous question plan, changing only what the follow-up names. Returns None if the text is not
    a follow-up, or there is no previous KPI question to follow. Plain rules: the LLM never fills gaps."""
    if not previous or previous.get("kind") != "kpi":
        return None
    t = (question or "").lower().strip()
    if COMPARE.search(t):
        return None  # comparisons are refused by plan_question with an honest message
    new_period = resolve_period(t, report_date)
    has_period = new_period != resolve_period("", report_date)
    by_revenue, by_margin, top = RANK_BY_REVENUE.search(t), RANK_BY_MARGIN.search(t), TOP_N.search(t)
    other_kpi = OTHER_KPI.search(t)
    changes = has_period or by_revenue or by_margin or top or other_kpi
    looks_like_follow_up = FOLLOW_UP.match(t) or len(re.findall(r"\w+", t)) <= 4
    if not (changes and looks_like_follow_up):
        return None
    plan = {k: previous[k] for k in PLAN_KEYS if k in previous}
    plan["period"] = new_period if has_period else previous["period"]
    plan["follow_up_of"] = {k: previous[k] for k in ("intent", "period", "top_n", "rank_by")}
    if other_kpi:
        plan["intent"] = "kpi_summary"
    if by_revenue or by_margin or top:
        plan["intent"] = "top_customers"
        plan.pop("customer_id", None), plan.pop("customer_name", None)
    if by_revenue:
        plan["rank_by"] = "revenue"
    if by_margin:
        plan["rank_by"] = "gross_margin"
    if top:
        plan["top_n"] = max(1, min(int(top.group(1)), 50))
    return plan
