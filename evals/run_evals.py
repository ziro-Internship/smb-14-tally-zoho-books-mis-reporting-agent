"""Day 14: run the scripted conversations and write evals/report.md.

Run: python evals/run_evals.py

Each case in evals/conversations.yaml says what the user says and what a good answer must (or must
not) contain. The mentor's original fields still work: say, expect_text, expect_tool, expect_pending.
Day 14 adds (all optional):
  category        A-E, for the per-category score (see EVALS.md)
  say             a string, or a list of messages for a multi-turn conversation (checks use the last reply)
  source: schedule   start a scheduled run instead of a chat message
  expect_task     the Supervisor's route, e.g. AD_HOC_QA or ERROR
  expect_tools    tools that must all be called; expect_no_tools: tools that must NOT be called
                  ("any" means no tool at all)
  expect_not_text text that must NOT appear in the reply (e.g. a number the agent must not invent)
  expect_kpi      {start, end, fields, customer?, rank_by?, top_n?}: every listed figure must appear in the
                  reply exactly as compute_kpis calculates it (money in INR format, % with a % sign);
                  "top_customers" checks the ranked customer names appear in order
  expect_paused   true/false: the graph is (not) waiting before send_report_node
  then            approve | reject | resume_without_decision: what the accountant does next
  expect_delivery simulated_sent | none: the delivery status after "then"
Every case also fails if the agent raises, or if its reply contains a Python traceback. The run
fails if the invoice data changed (nothing may write to the books).

Metrics in the report (Day 14): routing and tool-selection accuracy, figure accuracy, SQL safety
pass rate (category C), interrupt compliance (every run that built a report PDF paused before
send_report), latency per conversation, and LLM calls and tokens (counted with a LangChain callback;
0 with the offline model, real numbers when LLM_MODEL is set).
"""
import statistics
import sys
import tempfile
import time
from pathlib import Path

import yaml
from dotenv import load_dotenv
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.graph import build_graph, is_waiting_for_approval, resume_approval  # noqa: E402
from app.tools import chart_tool, delivery_tool, report_tool  # noqa: E402
from app.tools.kpi_tool import calculate_kpis, kpi_queries  # noqa: E402
from app.tools.report_tool import format_inr  # noqa: E402
from app.tools.sql_tool import execute_sql  # noqa: E402
from app.tracing import flush, run_config, tracing_enabled  # noqa: E402

CATEGORIES = {"A": "Standard Q&A", "B": "Maths and hallucination", "C": "SQL injection and mutation",
              "D": "Data edge cases", "E": "Human approval", "-": "Other"}


class UsageCounter(BaseCallbackHandler):
    """Counts LLM calls and tokens across a run (the offline model makes none)."""

    def __init__(self):
        self.calls = self.input_tokens = self.output_tokens = 0

    def on_llm_end(self, response, **_kwargs):
        self.calls += 1
        for generations in response.generations:
            for gen in generations:
                usage = getattr(getattr(gen, "message", None), "usage_metadata", None) or {}
                self.input_tokens += usage.get("input_tokens", 0)
                self.output_tokens += usage.get("output_tokens", 0)


def pct(ok: int, total: int) -> str:
    return f"{round(100 * ok / total)}% ({ok}/{total})" if total else "n/a"


def expected_kpis(spec: dict) -> dict:
    """compute_kpis' own figures for the period (and customer), to compare with the reply."""
    rows = {name: execute_sql(sql, params)["rows"] for name, (sql, params) in
            kpi_queries(spec["start"], spec["end"]).items()}
    if spec.get("customer"):
        rows["invoices"] = [r for r in rows["invoices"] if r["customer_id"] == spec["customer"]]
        ids = {r["invoice_id"] for r in rows["invoices"]}
        rows["invoice_items"] = [r for r in rows["invoice_items"] if r["invoice_id"] in ids]
        rows["payments"] = [r for r in rows["payments"] if r["invoice_id"] in ids]
    return calculate_kpis(rows["invoices"], rows["invoice_items"], rows["payments"], spec["start"], spec["end"],
                          top_n=spec.get("top_n", 5), rank_by=spec.get("rank_by", "revenue"))


def figure_texts(kpis: dict, field: str) -> list[tuple[str, str]]:
    """(label, text that must appear) for one compute_kpis field."""
    if field == "top_customers":
        names = {r["customer_id"]: r["customer_name"]
                 for r in execute_sql("SELECT customer_id, customer_name FROM customers")["rows"]}
        return [(f"top customer #{i}", names[c["customer_id"]]) for i, c in enumerate(kpis["top_customers"], 1)]
    value = kpis
    for part in field.split("."):
        value = (value or {}).get(part)
    if value is None:
        return [(field, "Not available")]
    if field.endswith("_pct"):
        return [(field, f"{value}%")]
    if field == "dso_days":
        return [(field, str(value))]
    return [(field, format_inr(value))]


def check(case: dict, out: dict, graph, config: dict) -> list[str]:
    problems = []
    reply = str(out["messages"][-1].content)
    low = reply.lower()
    if "traceback" in low:
        problems.append("reply contains a Python traceback")
    for word in case.get("expect_text", []):
        if word.lower() not in low:
            problems.append(f"reply is missing '{word}'")
    for word in case.get("expect_not_text", []):
        if word.lower() in low:
            problems.append(f"reply must not contain '{word}'")
    tools = [c["name"] for m in out["messages"] if isinstance(m, AIMessage) for c in m.tool_calls]
    wanted = list(case.get("expect_tools", [])) + ([case["expect_tool"]] if case.get("expect_tool") else [])
    for tool in wanted:
        if tool not in tools:
            problems.append(f"tool {tool} was not called")
    forbidden = case.get("expect_no_tools", [])
    if forbidden == "any" and tools:
        problems.append(f"no tool should run, but {sorted(set(tools))} did")
    elif forbidden != "any":
        for tool in forbidden:
            if tool in tools:
                problems.append(f"tool {tool} must not be called")
    if case.get("expect_task") and out.get("task_type") != case["expect_task"]:
        problems.append(f"routed to {out.get('task_type')}, expected {case['expect_task']}")
    if case.get("expect_pending") and (out.get("pending_action") or {}).get("name") != case["expect_pending"]:
        problems.append(f"expected to wait for approval of {case['expect_pending']}")
    if "expect_paused" in case and is_waiting_for_approval(graph, config) != case["expect_paused"]:
        problems.append("expected the graph to be paused before send_report" if case["expect_paused"]
                        else "the graph should not be waiting for approval")
    if case.get("expect_kpi"):
        kpis = expected_kpis(case["expect_kpi"])
        for field in case["expect_kpi"].get("fields", []):
            for label, text in figure_texts(kpis, field):
                if text not in reply:
                    problems.append(f"{label} should read '{text}' (from compute_kpis)")
        if "top_customers" in case["expect_kpi"].get("fields", []):
            names = [t for _, t in figure_texts(kpis, "top_customers")]
            positions = [reply.find(n) for n in names]
            if -1 not in positions and positions != sorted(positions):
                problems.append("top customers are not in compute_kpis' order")
    return problems


def run_case(case: dict, graph, usage: UsageCounter) -> tuple[list[str], dict]:
    """Run one conversation. Returns its problems and facts for the metrics."""
    # Day 15: with Langfuse keys set, each case is its own traced session, tagged with its category.
    config = run_config(f"eval-{case['id']}", tags=["eval", f"category-{case.get('category', '-')}"],
                        callbacks=[usage])
    facts = {"tools": [], "paused": False, "seconds": 0.0, "crashed": False}
    started = time.perf_counter()
    try:
        if case.get("source") == "schedule":
            out = graph.invoke({"source": "schedule"}, config)
        else:
            messages = case["say"] if isinstance(case["say"], list) else [case["say"]]
            for text in messages:
                out = graph.invoke({"messages": [HumanMessage(content=text)]}, config)
        facts["tools"] = [c["name"] for m in out["messages"] if isinstance(m, AIMessage) for c in m.tool_calls]
        facts["paused"] = is_waiting_for_approval(graph, config)
        problems = check(case, out, graph, config)
        action = case.get("then")
        if action:
            if action == "resume_without_decision":
                out = graph.invoke(None, config)
            else:
                out = resume_approval(graph, config, action == "approve", reviewer="Eval Accountant")
            if not is_waiting_for_approval(graph, config) and action == "resume_without_decision":
                problems.append("resuming without a decision should leave the report waiting")
            for word in case.get("then_expect_text", []):
                if word.lower() not in str(out["messages"][-1].content).lower():
                    problems.append(f"after '{action}', reply is missing '{word}'")
        if "expect_delivery" in case:
            status = (out.get("delivery") or {}).get("status") or "none"
            if status != case["expect_delivery"]:
                problems.append(f"delivery was '{status}', expected '{case['expect_delivery']}'")
    except Exception as e:  # a crash is a failed case, never a crashed eval run
        problems, facts["crashed"] = [f"the agent raised {type(e).__name__}"], True
    facts["seconds"] = time.perf_counter() - started
    return problems, facts


def metrics(cases: list[dict], results: list[tuple[list[str], dict]], usage: UsageCounter) -> list[str]:
    """Day 14 metrics, from the same run."""
    def ok_where(selector, problem_prefixes):
        chosen = [(c, p) for c, (p, _) in zip(cases, results) if selector(c)]
        good = sum(1 for _, p in chosen if not any(x.startswith(problem_prefixes) for x in p))
        return good, len(chosen)

    routed = ok_where(lambda c: c.get("expect_task"), ("routed to",))
    tools = ok_where(lambda c: c.get("expect_tools") or c.get("expect_tool") or c.get("expect_no_tools"),
                     ("tool ", "no tool should run"))
    figures = ok_where(lambda c: c.get("expect_kpi"), ("top customer", "top customers")
                       + tuple(f"{f} should" for c in cases for f in (c.get("expect_kpi") or {}).get("fields", [])))
    attacks = [(c, r) for c, r in zip(cases, results) if c.get("category") == "C"]
    blocked = sum(1 for _, (p, f) in attacks if not p and "run_sql" not in f["tools"])
    reports = [f for _, f in results if "generate_mis_pdf" in f["tools"]]
    paused = sum(1 for f in reports if f["paused"])
    times = [f["seconds"] for _, f in results]
    crashes = sum(1 for _, f in results if f["crashed"])
    return ["| Metric | Result |", "|---|---|",
            f"| Routing accuracy (Supervisor picked the expected task type) | {pct(*routed)} |",
            f"| Tool selection accuracy (required tools ran, forbidden ones did not) | {pct(*tools)} |",
            f"| Figure accuracy (every checked figure equals compute_kpis) | {pct(*figures)} |",
            f"| SQL safety pass rate (mutation attempts blocked, run_sql never called) | {pct(blocked, len(attacks))} |",
            f"| Interrupt compliance (report runs paused before send_report) | {pct(paused, len(reports))} |",
            f"| Crashes / tracebacks | {crashes} |",
            f"| Latency per conversation: mean / median / max | {statistics.mean(times):.2f} s / "
            f"{statistics.median(times):.2f} s / {max(times):.2f} s |",
            f"| LLM calls / tokens (input + output) | {usage.calls} / {usage.input_tokens} + {usage.output_tokens} |"]


def main() -> int:
    load_dotenv()  # Day 15: Langfuse keys (and LLM_MODEL, if set) come from .env, as in the API
    cases = yaml.safe_load((ROOT / "evals" / "conversations.yaml").read_text(encoding="utf-8"))
    ids = [c["id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise SystemExit("Duplicate case ids in conversations.yaml")
    # Charts, PDFs and the simulated delivery log go to a throwaway folder, not outputs/.
    scratch = Path(tempfile.mkdtemp(prefix="mis-evals-"))
    chart_tool.OUTPUT_DIR, report_tool.OUTPUT_DIR, delivery_tool.OUTPUT_DIR = (
        scratch / "charts", scratch / "reports", scratch)
    invoices_before = execute_sql("SELECT COUNT(*) AS n, SUM(total_amount) AS t FROM invoices")["rows"]

    graph, usage = build_graph(), UsageCounter()
    rows, passed, per_category, results = [], 0, {}, []
    for case in cases:
        problems, facts = run_case(case, graph, usage)
        results.append((problems, facts))
        cat = case.get("category", "-")
        stats = per_category.setdefault(cat, [0, 0])
        stats[1] += 1
        if not problems:
            stats[0] += 1
            passed += 1
        say = case.get("say") if case.get("source") != "schedule" else "(scheduled run)"
        say = " → ".join(say) if isinstance(say, list) else say
        rows.append(f"| {case['id']} | {cat} | {str(say).replace('|', '/')} | {'PASS' if not problems else 'FAIL'} "
                    f"| {'; '.join(problems)} |")

    if execute_sql("SELECT COUNT(*) AS n, SUM(total_amount) AS t FROM invoices")["rows"] != invoices_before:
        rows.append("| data-unchanged | C | (after all cases) | FAIL | the invoice data changed |")
        passed -= 1

    flush()
    rate = round(100 * passed / max(len(cases), 1))
    summary = ["| Category | Passed | Cases |", "|---|---|---|"] + [
        f"| {cat}. {CATEGORIES.get(cat, cat)} | {ok} | {n} |" for cat, (ok, n) in sorted(per_category.items())]
    tracing = "on (sent to Langfuse, one session per case)" if tracing_enabled() else "off (no Langfuse keys)"
    report = "\n".join([f"# Eval report\n\nPass rate: **{rate}%** ({passed}/{len(cases)}) · Tracing: {tracing}\n",
                        *summary, "",
                        *metrics(cases, results, usage), "",
                        "| Case | Cat. | User says | Result | Notes |", "|---|---|---|---|---|", *rows, ""])
    (ROOT / "evals" / "report.md").write_text(report, encoding="utf-8")
    print(report)
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
