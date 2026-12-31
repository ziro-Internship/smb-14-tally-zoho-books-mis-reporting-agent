# Agent design (Day 5)

> Design document. Tools are built on Days 6–7, prompts and model on Day 8, the graph on Days 9–11 and the API on Day 12. All data is synthetic ([DATA_CARD.md](DATA_CARD.md)).
>
> **Built so far:** all five tools, registered in `TOOLS`: `run_sql` (Day 6, [sql_tool.py](app/tools/sql_tool.py)), and `compute_kpis`, `make_chart`, `generate_mis_pdf` and a **simulated** `send_report` with its approval record (Day 7, [kpi_tool.py](app/tools/kpi_tool.py), [chart_tool.py](app/tools/chart_tool.py), [report_tool.py](app/tools/report_tool.py), [delivery_tool.py](app/tools/delivery_tool.py)). The Supervisor and Commentary Writer agents with structured outputs (Day 8, [agents.py](app/agents.py)). **Day 9: the supervisor graph runs end to end** ([graph.py](app/graph.py) for routing and wiring, [nodes.py](app/nodes.py) for the nodes, [state.py](app/state.py), [planning.py](app/planning.py)), including the approval gate and `/approve`. **Day 10: conversation memory** per `thread_id`, with follow-up questions answered from the thread's previous question (section 3). **Day 11: human approval with `interrupt_before` and guardrails**: the graph always stops before `send_report_node`, a decision must be recorded before anything is sent, the commentary prompt carries a zero-LLM-maths guardrail, and `run_sql` checks its parameters (sections 5.5, 10 and 12). **Day 12: a local web chat channel** on the same API (section 10). **Day 13: edge cases**: the SQL Agent's failed queries are retried at most twice, periods outside the books get "no data", and read-only Tally / Zoho Books importers exist but are not wired in yet (sections 5.2, 12 and 13). **Day 14: questions about one customer, and an evaluation harness** of 30 scripted conversations, all passing (sections 5.2 and 14). **Day 15: Langfuse tracing** of every node, tool and LLM call, on only when the Langfuse keys are set (section 15). **Day 16: deployed in a container** on Render, with a smoke test and a CI container build; a missing model package or a failing model provider no longer stops the agent (sections 12 and 16). **Day 17: client profiles**: everything about a business (name, recipients, financial year, weekly or monthly report, where its books are, its Tally ledger names) is in a YAML profile, so switching clients needs no code change; a second synthetic client on Tally exports passes the swap test (section 17). The full suite has 413 passing tests. Where the build differs from this design, the section says so in an *As built (Day N)* note. Still design: the rejection-revision loop, period comparison, ageing, the Monday scheduler and a persistent checkpointer.

## 1. Project Overview

The **SMB-14 Tally / Zoho Books MIS Reporting Agent** helps owners and finance heads of small Indian businesses get answers from their books without waiting for the accountant ([PROBLEM.md](PROBLEM.md)). It does two jobs:

1. **Ad-hoc Q&A.** Answers plain-English questions such as "Which customer gave the highest gross margin this quarter?" or "How much is overdue?" within a minute.
2. **Scheduled MIS reports.** Every Monday it builds a weekly MIS report (KPIs, charts, short commentary) as a PDF. An accountant reviews it, and only after their explicit "yes" is it sent.

It works on the four tables in [DATA_SCHEMA.md](DATA_SCHEMA.md): `customers`, `invoices`, `invoice_items`, `payments`, generated into `data/*.csv` by `scripts/generate_data.py`.

**The one rule that shapes the whole design: the LLM never does financial maths.** It reads questions, picks or writes queries, and explains results. Deterministic Python code calculates every number.

## 2. Architecture Overview

A **supervisor** graph in LangGraph routes each request to a small set of **worker** nodes. Workers do one job each and talk only through the shared state.

| Layer | Nodes | Uses the LLM? |
|---|---|---|
| Routing | Supervisor | Yes: classifies the request (rules first, LLM only if unclear) |
| Data access | SQL Agent, Data Collection step | Yes for writing SQL; no for running it |
| Calculation | Data Analysis Agent | **No.** Calls `compute_kpis` only |
| Reporting | MIS Report Agent | No: builds the report structure, calls `make_chart` and `generate_mis_pdf` |
| Language | Commentary Agent (also the "Response Generator" for Q&A) | Yes: writes words around numbers it is given |
| Control | Approval gate (`interrupt()`; built on Day 11 as `interrupt_before` on the send step), Send step | No |

**How it fits the existing code (mentor's template):**

- `app/graph.py` had the template's `agent → approval → tools`. The supervisor graph **keeps the same idea**: risky tools stop at an approval node first. The `approval` node becomes the HITL gate in front of `send_report`. *As built (Day 9): the template graph was replaced; `build_graph(llm, checkpointer)` keeps its signature, so `app/api.py`, the CLI and `evals/run_evals.py` still call it the same way.*
- `app/state.py`'s `AgentState` is **extended**, not replaced. `messages`, `pending_action` and `approved` stay, so `app/api.py`'s `/chat` and `/approve` endpoints keep working.
- `app/tools/__init__.py`'s `TOOLS` and `NEEDS_APPROVAL` stay the place where tools are registered. `send_report` joins `NEEDS_APPROVAL` alongside the template's `send_message`, and `config/client.yaml` lists it under `needs_approval`.
- `app/llm.py`'s `OfflineLLM` stays. In offline mode the SQL Agent uses query templates only (section 5.2), so tests and evals still run without an API key.
- The `MemorySaver` checkpointer is kept for tests. For real scheduled reports, which may wait days for approval, a persistent checkpointer (e.g. `SqliteSaver`) is needed (section 13). *As built (Day 10): `build_graph()` compiles with `MemorySaver` unless another checkpointer is passed in. It holds both the chat memory and the approval pause.*

**Data access.** On `run_sql`'s first call, the CSVs in `data/` are loaded into a **read-only, in-memory SQLite database** (Python's built-in `sqlite3`). They are loaded once per process, so the app must be restarted after the data is regenerated. `run_sql` is the only code that touches the database. *(Built on Day 6.)*

## 3. State Definition

One state object flows through the graph. Each node reads what it needs and returns only the fields it changes.

```python
"""app/state.py (Day 9): extends the template's AgentState."""
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages

TaskType = Literal["adhoc_qa", "mis_report", "unsupported"]
ApprovalStatus = Literal["not_required", "pending", "approved", "rejected"]


class AgentState(TypedDict, total=False):
    # Kept from the template
    messages: Annotated[list[BaseMessage], add_messages]   # chat history; appended, never replaced
    pending_action: dict[str, Any] | None                   # risky tool call waiting for a human (shown by /chat)
    approved: bool                                          # template flag; mirrors approval_status == "approved"

    # Request
    user_query: str                                         # the question or "weekly MIS for <period>"
    task_type: TaskType                                     # set by the supervisor

    # Data
    sql_query: str | None                                   # validated SELECT with :named placeholders
    sql_params: NotRequired[dict[str, Any]]                 # values bound to those placeholders
    sql_results: list[dict[str, Any]]                       # rows returned by run_sql
    kpi_data: dict[str, Any]                                # output of compute_kpis (Decimal values as strings)

    # Report
    report_data: dict[str, Any]                             # period, sections, KPIs, commentary, revision notes
    chart_paths: list[str]                                  # PNG files from make_chart
    pdf_path: str | None                                    # PDF from generate_mis_pdf

    # Approval and delivery
    approval_status: ApprovalStatus                         # see section 10
    recipient: str | None                                   # where the approved report goes (from client.yaml)

    # Errors
    error_message: str | None                               # last error, in plain words; routes to the error path
```

| Field | Who writes it | Purpose |
|---|---|---|
| `messages` | every node that speaks | Chat history. `add_messages` appends, so a node returns only its new message. |
| `pending_action` | approval gate | The `send_report` call waiting for a human. `/chat` already returns it, so the user sees what is waiting. |
| `approved` | `/approve` endpoint | Template flag, kept for API compatibility. The graph treats `approval_status` as the source of truth. |
| `user_query` | entry point / scheduler | The question in the user's words, or the scheduled job's request, e.g. "weekly MIS for 2025-W14". |
| `task_type` | Supervisor | `adhoc_qa`, `mis_report` or `unsupported`. Decides which branch runs. |
| `sql_query` | SQL Agent / Data Collection | The SQL to run. Only set after it passes validation. Uses `:named` placeholders, never pasted-in values. |
| `sql_params` | SQL Agent / Data Collection | Values for the placeholders, e.g. `{"start": "2025-04-01", "end": "2025-06-30"}`. Bound by `sqlite3`, so user text can't change the query. |
| `sql_results` | `run_sql` | Raw rows as SQLite returns them: money as plain numbers (`47200`, `1976.24`), dates as ISO text, empty `gstin` as `None`. `compute_kpis` converts amounts to `Decimal` before any maths, because SQL sums over decimals use floating point. |
| `kpi_data` | Data Analysis Agent (`compute_kpis`) | Every number the answer or report may show: revenue, cost, margin, GST, outstanding, ageing, period-on-period change. |
| `report_data` | MIS Report Agent, Commentary Agent | The report being built: period, section order, KPI table, commentary text, reviewer comments and revision count, and the SHA-256 of the approved PDF. |
| `chart_paths` | MIS Report Agent (`make_chart`) | Paths to chart images that go into the PDF. |
| `pdf_path` | MIS Report Agent (`generate_mis_pdf`) | The PDF the accountant reviews and `send_report` sends. |
| `approval_status` | Approval gate | `not_required` (Q&A), `pending`, `approved` or `rejected`. `send_report` refuses to run unless it is `approved`. |
| `recipient` | Scheduler, from `config/client.yaml` | Email address or channel ID for the approved report. Never taken from LLM output. |
| `error_message` | any node | Set when a step fails. The graph routes to the error path, which tells the user what failed and stops; it never continues with partial numbers. |

`sql_params` is the one field added beyond the requested list. It is needed for parameterized SQL (section 12).

*As built (Day 9)* in [app/state.py](app/state.py). All twelve requested fields exist, plus the template's `messages`, `pending_action` and `approved`. Differences from the sketch above:

| Field | Built as |
|---|---|
| `task_type` | `AD_HOC_QA`, `MIS_REPORT`, `CLARIFICATION` or `ERROR` (the Day 8 Supervisor's labels). `unsupported` became `ERROR`; vague requests get their own `CLARIFICATION`. |
| `next_action` | New: the Supervisor's `sql_agent`, `data_collection`, `ask_user` or `report_error`. |
| `source`, `report_date` | New: `"user"` or `"schedule"`, and the date period words are measured from (default: the last live invoice date, 2025-12-20; override with `MIS_REPORT_DATE`). |
| `query_plan` | New, replaces `sql_params`: the period, what to fetch and how to rank (`top_n`, `rank_by`). The SQL and its `:named` parameters live here. |
| `sql_results` | A dict of row lists, one per query (`invoices`, `invoice_items`, `payments`, `customers`, or `rows` for the SQL Agent). |
| `commentary` | New: the Commentary Writer's structured output. |
| `report_data` | Not built: period and KPIs are in `kpi_data`, commentary in `commentary`, the PDF hash in the approval record. |
| `approval_token`, `delivery` | New: the one-time approval token (never shown to the LLM) and `send_report`'s result. |
| `sql_error`, `retry_count` | New (Day 13): why the SQL Agent's last query failed (shown to it on the retry), and how many corrections were asked for this turn (at most 2). Reset every turn. |
| `query_plan.customer_id`, `customer_name` | New (Day 14): set when a question names one customer; `kpi_node` then calculates on that customer's rows only. |

The checkpointer keeps a thread's state between turns, so the Supervisor clears the previous turn's fields at the start of each request.

### Conversation memory (Day 10)

**Where it lives:** the `MemorySaver` checkpointer stores each thread's state under its `thread_id`. `/chat` passes the caller's `thread_id` with every message, so one conversation keeps one thread, and different `thread_id`s never see each other's history, follow-up context or pending approval.

**What is remembered:**

| Kept between turns | Cleared at the start of each turn |
|---|---|
| `messages` (the whole chat, through `add_messages`) | `query_plan`, `sql_query`, `sql_results`, `kpi_data`, `commentary` |
| `last_plan` (new): the last answered question's plan: intent, period, `top_n`, `rank_by` | `chart_paths`, `pdf_path`, `approval_token`, `approval_status`, `recipient`, `delivery`, `pending_action`, `approved`, `error_message` |
| `report_date` | |

Figures are never carried over: each turn fetches its rows and calculates them again. Only the *question* is remembered.

**Follow-up questions** (`plan_follow_up()` in [planning.py](app/planning.py), plain rules, no LLM). A message counts as a follow-up when there is a `last_plan` in the thread, the message starts like a follow-up ("and", "what about", "how about", "same for", "now", "also") or is four words or fewer, **and** it names something to change. Only that part changes:

| After "Show me the top 5 customers by gross margin." | Becomes |
|---|---|
| "What about last month?" | Top 5 by gross margin, November 2025 |
| "and by revenue?" | Same period, ranked by sales |
| "top 3?" | Top 3, same period and ranking |
| "and GST?" | Key-figures summary for the same period |

The answer starts with "Following up on your previous question." Safety rules for follow-ups:
- A follow-up gives the same figures as the full question asked in a new thread (tested).
- With no previous question in the thread, the agent asks what is meant instead of guessing.
- Refusals still win: "and expenses last month?" is refused like any expenses question.
- Follow-ups never pause for approval. Only answered questions become context, so an MIS report is never "followed up".
- Comparisons ("compare that vs last quarter") are not treated as follow-ups.

**Approval and memory:** the pause before `send_report` is saved in the same checkpoint, so the chat history survives it, and `/approve` for one `thread_id` can't release another thread's report.

## 4. Supervisor Agent

**Job:** understand the request, set `task_type`, and route to the right worker. It never answers questions or touches data itself.

**Classification, rules first:**

| Request | `task_type` | Why |
|---|---|---|
| Arrives from the scheduler (`source = "schedule"`) | `mis_report` | Scheduled runs never need the LLM to decide |
| User asks for a report ("send me this week's MIS") | `mis_report` | Same branch, same approval gate |
| A question about sales, margin, GST, invoices, payments, customers | `adhoc_qa` | |
| Outside the data (expenses, bank balance, payroll, stock, forecasts) | `unsupported` | These tables don't exist yet ([DATA_CARD.md](DATA_CARD.md) section 10). Says so instead of guessing (story 6). |

Keyword rules handle the clear cases. The LLM is asked only when rules can't decide, and its answer must be one of the three labels; anything else counts as `unsupported`.

**Routing:**

- `adhoc_qa` → SQL Agent
- `mis_report` → Data Collection
- `unsupported` → Commentary Agent, which explains what the agent can answer
- Any node sets `error_message` → error path → END

**Guardrails:** the Supervisor cannot call tools. It only writes `task_type` (and `user_query` for scheduled runs). On a loop back after a rejected report, it routes straight to the MIS Report Agent; it doesn't re-classify.

*As built (Days 8–9):* `supervisor_node` calls `route_request()`. Rules decide the clear cases; the LLM's structured `RoutingDecision` is used only when they can't, and an invalid one becomes a clarification question. `AD_HOC_QA` → `ad_hoc_qa_node`; `MIS_REPORT` → `sql_node` (with the MIS plan); `CLARIFICATION` and `ERROR` reply and end without running any tool. Requests to change records or to send without approval are `ERROR`.

## 5. Worker Agents

*As built (Day 9):* each worker is a node in [app/nodes.py](app/nodes.py):

| Design role | Node(s) | Uses the LLM? |
|---|---|---|
| Supervisor | `supervisor_node` | Only when the rules can't decide |
| SQL Agent | `ad_hoc_qa_node` (plans) + `sql_node` (runs) | Only for a question no template covers |
| Data Collection | `supervisor_node` sets the MIS plan, `sql_node` runs it | No |
| Data Analysis Agent | `kpi_node` | No |
| Commentary Agent / Response Generator | `commentary_node` | Yes, checked; offline it uses the template |
| MIS Report Agent | `mis_report_node` | No |
| Approval gate, Send step | `approval_node`, `send_report_node` | No |
| Error path | `error_node` | No |

### 5.1 Data Collection step (scheduled MIS)

Not an LLM. For a weekly report it fills `sql_query` / `sql_params` from **fixed, reviewed query templates** for the report period and the period before it (sales by day, margin by customer, GST split, receivables ageing), then calls `run_sql`. Scheduled reports therefore never depend on generated SQL.

### 5.2 SQL Agent (ad-hoc Q&A)

**Job:** turn a plain-English question into one safe, read-only query.

1. **Template first.** If the question matches an approved query template (revenue for a period, margin by customer, overdue invoices, outstanding by customer, quarter vs quarter), it fills that template's parameters. Most common questions take this path, and it's the only path in offline mode.
2. **Generated SQL second.** Otherwise the LLM writes a `SELECT` using only the schema it is shown (the four tables and their columns), with `:named` placeholders for every value taken from the question, plus the `sql_params` dict.
3. **Validate** (section 12) before anything runs. A failed check sends the error back to the LLM once for a fix; a second failure sets `error_message`.
4. **Run** with `run_sql`.

**Rules:** only the four approved tables; `SELECT` only; no `SELECT *`; at most 1,000 rows. SQL may filter, join, group and **sum stored columns**. Derived KPIs (margin %, outstanding, ageing buckets, growth %) are **not** calculated in SQL; that's `compute_kpis`' job, so there is exactly one definition of each KPI.

**Dates:** "this quarter" and "this month" are resolved by Python from the report date, not by the LLM. Quarters follow the Indian financial year (Q1 = April–June). Data covers calendar 2025 only, so a question about 2024 gets "no data for that period".

*As built (Day 9)* in [app/planning.py](app/planning.py):
- **Templates:** *top N customers* by revenue or by gross margin, and the *KPI summary* (sales, COGS, margin, GST, receivables, DSO). No period words means the year to date.
- **Generated SQL:** with a real LLM, the SQL Agent ([prompt](app/prompts/sql_agent.md)) returns a structured `SqlPlan` (query, `:named` params, explanation). It is checked with `validate_sql` and refused if it uses `SELECT *`; `run_sql` checks it again. The answer is a table of the returned rows, written by code.
- *Day 13: retry loop.* A generated query that fails its checks (an unknown table such as `vouchers`, a write, `SELECT *`) or fails when run (an unknown column) goes back to `ad_hoc_qa_node`, the SQL generator, with the previous query and the error. This happens at most `MAX_SQL_RETRIES = 2` times; after that the user gets "I couldn't build a safe query for that question after 3 attempts", with no figures. A bad query never reaches the database. The fixed KPI and report queries are reviewed SQL, so they are not retried.
- *Day 13: dates.* A year in the question is used, never replaced by the report year ("revenue in 2024", "January 2026", "Q1 2024" = Q1 of FY 2024-25). A period wholly outside the books (`outside_data()`) gets "There is no data for …: the books cover 2025-01-15 to 2025-12-20", with no figures; for a report, nothing is built or sent for approval. A period inside the books with no sales is a real zero and is answered.
- *Day 14: one customer.* `find_customer()` looks the customer up in the `customers` table, by ID (`C022`) or full name ("Chahal Enterprises"), never by guessing. Found, with an amount word (sales, margin, owe, …): the plan is `customer_kpis` and `kpi_node` runs `calculate_kpis` on that customer's invoices, items and payments only. Not found (`C999`, "customer Ravi Textiles"): "There is no customer … in the books", with no figures. A name matching several customers gets a question back. A partial name ("Chemicals") is not matched, so the question is answered for the whole business.
- **Offline**, a question no template covers gets a hint with an example question. Comparison ("vs last quarter") and overdue / ageing questions say they aren't built yet instead of guessing.
- *Day 10:* before any of this, `supervisor_node` checks whether the message is a follow-up to the thread's last question (section 3, Conversation memory). If it is, that plan is reused with the change and `ad_hoc_qa_node` doesn't plan again.

### 5.3 Data Analysis Agent

**Job:** turn rows into checked numbers. **No LLM call.**

- Calls `compute_kpis(sql_results, metrics, period)` and stores the result in `kpi_data`.
- Checks the result is usable: empty results become an explicit "no data" result (story 6), and a division by zero, e.g. margin on zero revenue, becomes "not available" instead of 0%.
- Never rounds, estimates or "fills in" a number. If something can't be calculated, `kpi_data` says so and the Commentary Agent passes that on.

*As built (Day 9):* `kpi_node` calls `calculate_kpis()` (the same function the `compute_kpis` tool uses) on the rows `sql_node` fetched with `kpi_queries()`, so the graph and the tool read exactly the same rows. New on Day 9: `top_n` and `rank_by="gross_margin"`. If any customer has no cost data, the gross-margin ranking is "not available" rather than partial. Customer names are added from the `customers` table, never generated.

### 5.4 MIS Report Agent

**Job:** assemble the weekly MIS report. No LLM call.

- Builds `report_data`: period, section order and the KPI table from `kpi_data`. Must-have KPIs: sales, gross margin, GST, receivables ageing. Cash position is marked "not available" until bank data exists.
- Calls `make_chart` for each chart (daily sales, top customers by margin, ageing buckets) and stores the paths in `chart_paths`.
- Asks the Commentary Agent for the narrative, then calls `generate_mis_pdf` and stores `pdf_path`.
- On a **rejected** report, it reads the reviewer's comment from `report_data["review_comments"]`, regenerates the commentary and/or PDF, increases `report_data["revision"]`, and goes back to the approval gate. After **3 rejections** it stops and sets `error_message`.

*As built (Day 9):* `mis_report_node` calls `charts_for_kpis` and `build_mis_pdf` with `kpi_data` and the checked commentary, then `request_approval` for the PDF. It sets `pdf_path`, `chart_paths`, `approval_token`, `approval_status = "pending"`, `pending_action` (the waiting `send_report`) and `recipient` from `report_recipient` in `config/client.yaml`. *(Day 17: from the active client profile, which also gives the PDF's company name, title, "For …" line and file name, and the approver named in the pause message; section 17.)* Ageing charts and the cash line aren't built. **The revision loop isn't built yet:** a rejected report ends with "not sent", and a new report must be requested.

### 5.5 Commentary Agent (also the Response Generator)

**Job:** explain numbers in plain English. It is the only worker that writes free text for the user.

- **Input:** `kpi_data` only (plus the question). It never sees the raw database.
- **Output:** a short answer for Q&A, or 3–6 sentences of commentary for the MIS report. "Why" is explained only through what the tools found, e.g. "sales fell 12%, mostly because Customer X ordered ₹4.2 L less" ([PROBLEM.md](PROBLEM.md) story 4).
- **No invented numbers:** every number in the text must appear in `kpi_data`. A post-check extracts the numbers from the draft and compares them with `kpi_data`. If any number isn't found, the draft is rejected and rewritten once; if it fails again, the answer falls back to a plain KPI table with no commentary.

*As built (Day 11): zero-LLM-maths guardrail.* The [commentary prompt](app/prompts/commentary.md) opens with a guardrail section: the TOOL RESULTS are verified KPI values calculated by Python from read-only SQL rows; the model must use them exactly and never calculate, estimate, round, convert or "correct" a figure; never invent a missing metric (expenses, cash, forecasts, last period); and call a missing or `not_available` value "not available" with its reason. The prompt also says drafts are checked by code. Tests confirm `commentary_node` receives the real `compute_kpis` results, and that a draft with an invented figure, a calculated change ("improved by 12.5%") or a metric that doesn't exist never reaches the answer or the PDF.

*As built (Days 8–9):* the check is in `write_commentary()`. After one failed rewrite it falls back to a fixed template that only quotes `kpi_data`. In the graph, a Q&A answer's figures and names are written **by code** from `kpi_data` (`facts_answer()` in nodes.py); the commentary follows them. For an MIS report, the commentary becomes the PDF summary.

## 6. Tools and Responsibilities

Tools live in `app/tools/` (Days 6–7), are registered in `TOOLS`, and each has unit tests in `tests/`. Only `send_report` changes anything outside the agent, so it is the only tool that needs approval.

| Tool | Inputs | Output | Responsibility | Needs approval? |
|---|---|---|---|---|
| `run_sql(query, params)` **(built, Day 6)** | One `SELECT` as text; optional dict of `:named` parameter values | JSON text: `{"columns", "rows", "row_count", "truncated"}`, or `{"error": "<safe message>"}`. Python code calls `execute_sql()`, which returns the same thing as a dict. | Runs **only** validated, read-only SQL on the in-memory SQLite copy of `data/*.csv`. Validates every query itself, binds parameters, returns at most 1,000 rows, stops after 5 s. Never raises for a bad query. | No |
| `compute_kpis(period_start, period_end, as_of, input_tax_credit)` **(built, Day 7)** | Period dates (YYYY-MM-DD); optional as-of date for receivables; optional input tax credit | JSON: revenue, COGS, gross margin and %, output GST split, GST payable, receivables, DSO, sales trend, top customers (money as strings), plus `"not_available"` reasons and `"assumptions"` | The **only** place financial maths happens. Fetches its rows through `run_sql`, then calls the pure function `calculate_kpis(invoices, invoice_items, payments, …)`, which graph code and tests use directly. `Decimal`, round-half-up to the paisa, formulas in section 11. Same input always gives the same output. | No |
| `make_chart(period_start, period_end)` **(built, Day 7)** | Period dates | JSON: PNG paths, and a reason for any chart with no data | Draws the sales-trend and top-customers charts with Matplotlib into `outputs/charts/`. Graph code calls `draw_chart(kind, data, title, out_dir)` or `charts_for_kpis(kpis)` with `kpi_data` directly. It plots; it never calculates. | No |
| `generate_mis_pdf(period_start, period_end, summary)` **(built, Day 7)** | Period dates; commentary text | JSON: `pdf_path`, `sha256` | Builds the A4 MIS PDF with ReportLab in `outputs/reports/`: period, KPI table in INR, top customers, charts, summary, not-available notes, synthetic-data footer. Missing charts are noted, not fatal. Graph code calls `build_mis_pdf(kpis, chart_paths, summary)` with `kpi_data` directly. | No |
| `send_report(pdf_path, recipient, approval_token)` **(built as a simulation, Day 7)** | PDF path; email or `+91` mobile; one-time token from the accountant's approval | JSON: `simulated_sent` with a delivery ID, or `not_sent` with the reason | **Simulation only:** writes to `outputs/deliveries.jsonl`; no email or message is sent. **Refuses** unless the token is approved, was issued for this PDF, the PDF is unchanged (same SHA-256), and the token hasn't been used. In `NEEDS_APPROVAL` and `client.yaml`. | **Yes, always** |

Credentials for sending (SMTP or WhatsApp API keys) come from `.env` only and are never logged, put in state, or shown to the LLM. None exist yet: Day 7's `send_report` uses no network and no credentials.

**Why the AI-facing tools take dates, not numbers (Day 7):** if `make_chart` or `generate_mis_pdf` accepted KPI values from the LLM, a made-up number could reach a chart or the PDF. So the versions the LLM can call take only a period and calculate inside; the functions that take `kpi_data` are for graph code only.

## 7. Ad-hoc Q&A Workflow

```
User question → Supervisor → SQL Agent (template or Text-to-SQL) → SQL validation → run_sql
             → Data Analysis Agent (compute_kpis) → Commentary Agent (Response Generator) → final answer
```

Example: **"Which customer generated the highest gross margin this quarter?"**

1. **Supervisor:** a margin question about the data → `task_type = "adhoc_qa"`.
2. **SQL Agent:** matches the *margin by customer* template. Python resolves "this quarter" from the report date; `sql_params = {"start": "2025-10-01", "end": "2025-12-31"}`.
3. **Validation:** a single `SELECT` on allowed tables, read-only → passes.
4. **`run_sql`:** returns revenue and cost per customer for invoices in the period (Draft and Cancelled excluded).
5. **`compute_kpis`:** gross profit and margin % per customer, ranked by profit in ₹ with margin % alongside (PROBLEM.md story 1).
6. **Commentary Agent:** "Your highest-margin customer this quarter was … with ₹… gross profit (…%)." Every figure comes from `kpi_data`.
7. **Answer** returned through `/chat`. `approval_status` stays `not_required`. **The Q&A branch has no path to `send_report`.**

The other example questions follow the same path with different templates: *revenue this month* (total revenue), *overdue invoices* (outstanding past `due_date`, with ageing), *outstanding amount* (invoice total minus completed payments), and *this quarter vs last quarter* (revenue for both periods, with the change in ₹ and % from `compute_kpis`).

*As built (Day 9):* `supervisor_node → ad_hoc_qa_node → sql_node → kpi_node → commentary_node → END`. Tested end to end on the synthetic data with **"Show me the top 5 customers by gross margin."** (2025 year to date): the ranking comes from `run_sql` rows and Python's gross margin, and a test checks it against a separate SQL calculation. The leader is Chahal Enterprises Pvt Ltd (C003) at ₹7,14,049.54 (24.02%). *Revenue this month* and *outstanding amount* work through the KPI summary template. *Overdue invoices* and *this quarter vs last quarter* are not built yet (section 11), and the agent says so.

*Day 14:* questions about one customer follow the same path with the `customer_kpis` plan: "How much does C022 owe?" answers with Patla Foods Pvt. Ltd.'s receivables and sales, calculated by `compute_kpis` on its rows only.

## 8. Scheduled MIS Workflow

```
Schedule trigger → Supervisor → Data Collection → run_sql → compute_kpis → make_chart
                → Commentary Agent → generate_mis_pdf → Human approval (interrupt) → send_report → END
```

1. **Trigger:** an external scheduler (cron, Windows Task Scheduler, or a job calling the API) starts the graph every Monday at 07:00 Asia/Kolkata (`config/client.yaml` timezone) with `source = "schedule"` *(Day 17: the scheduled request follows the profile's `reporting.mis_frequency`, so a monthly client gets the month)* and `user_query = "weekly MIS for <ISO week>"`. Each run gets its own `thread_id`, e.g. `mis-2025-W14`, so a paused run can be resumed later.
2. **Supervisor** → `task_type = "mis_report"`.
3. **Data Collection** fills the fixed report queries for this week and last week, and **`run_sql`** runs them.
4. **Data Analysis** → **`compute_kpis`**: sales, gross profit and margin, GST, receivables ageing and week-on-week change.
5. **MIS Report Agent** → **`make_chart`** for each chart.
6. **Commentary Agent** writes the narrative from `kpi_data`.
7. **MIS Report Agent** → **`generate_mis_pdf`** → `pdf_path` and its SHA-256.
8. **Approval gate** pauses the graph with `interrupt()` and waits for the accountant (section 10). *(Day 11: the pause is `interrupt_before=["send_report_node"]`, after `approval_node`.)*
9. **Approved** → **`send_report`** to `recipient` → END. **Rejected** → back to step 6/7 with the reviewer's comment.

Target from [PROBLEM.md](PROBLEM.md): the report is ready for review by 09:00 Monday.

*As built (Day 9):* `supervisor_node → sql_node → kpi_node → commentary_node → mis_report_node → approval_node` (paused), then `send_report_node` on approval. A run with `{"source": "schedule"}` and no message makes the weekly report. The week is the 7 days ending on the report date (2025-12-14 to 2025-12-20 on this data), or the period named in a user's request ("monthly MIS report for November"). Week-on-week change isn't built. The Monday trigger itself (cron calling the graph) isn't built yet.

## 9. Mermaid Architecture Diagrams

### Diagram 1: Ad-hoc Q&A workflow

```mermaid
flowchart TD
    U["User question via /chat"] --> SUP{"Supervisor: classify request"}
    SUP -->|adhoc_qa| SQLA["SQL Agent: pick template or write SELECT with :params"]
    SUP -->|unsupported| COMU["Commentary Agent: explain what data is available"]
    SUP -->|mis_report| MIS["Go to Diagram 2: MIS workflow"]

    SQLA --> VAL{"SQL validation: SELECT only, allowed tables, single statement"}
    VAL -->|fails once| SQLA
    VAL -->|fails twice| ERR["Error path: set error_message"]
    VAL -->|passes| RUN[["run_sql: read-only SQLite, bound params"]]

    RUN -->|rows| DA["Data Analysis Agent"]
    RUN -->|DB error| ERR
    DA --> KPI[["compute_kpis: Decimal maths in Python"]]
    KPI -->|no rows| NODATA["kpi_data says: no data for this period"]
    KPI -->|kpi_data| RG["Commentary Agent as Response Generator"]
    NODATA --> RG

    RG --> CHK{"Every number in the draft is in kpi_data?"}
    CHK -->|yes| ANS(["Final answer to user"])
    CHK -->|no, after one rewrite| TABLE["Fallback: plain KPI table, no commentary"]
    TABLE --> ANS
    COMU --> ANS
    ERR --> ANSERR(["Plain-English error, no numbers"])
```

### Diagram 2: Scheduled MIS workflow with approval gate

```mermaid
flowchart TD
    T(["Schedule trigger: Monday 07:00 IST"]) --> SUP{"Supervisor: classify request"}
    SUP -->|mis_report| DC["Data Collection: fixed report query templates"]
    DC --> RUN[["run_sql: this week and last week"]]
    RUN --> KPI[["compute_kpis: sales, margin, GST, ageing, change"]]
    KPI --> MRA["MIS Report Agent: build report_data"]
    MRA --> CH[["make_chart: PNG per chart"]]
    CH --> COM["Commentary Agent: narrative from kpi_data only"]
    COM --> PDF[["generate_mis_pdf: PDF plus SHA-256"]]

    PDF --> GATE{{"Approval gate: interrupt, status = pending"}}
    GATE -.->|graph paused, state checkpointed| REV["Accountant reviews the PDF"]
    REV -.->|resume with decision| DEC{"Approval decision"}

    DEC -->|approved| SEND[["send_report: checks status and PDF hash"]]
    DEC -->|rejected, revision below 3| REVISE["MIS Report Agent: apply reviewer comments"]
    DEC -->|rejected 3 times| STOP["Stop: set error_message, nothing sent"]
    REVISE --> COM

    SEND --> DONE(["Report delivered to recipient"])
    RUN -->|error| ERR["Error path: no report, notify accountant"]
    KPI -->|error| ERR
```

Legend: `[[...]]` = Python tool, `{...}` = decision, `{{...}}` = the human approval gate, dotted lines = the pause while waiting for a person.

### Diagram 3: the graph as built (Days 9–13)

Node names as in [app/graph.py](app/graph.py). Solid arrows are edges in the compiled graph; dotted arrows are the pause and the person's decision.

```mermaid
flowchart TD
    S([START]) --> SUP{"supervisor_node"}
    SUP -->|AD_HOC_QA| QA["ad_hoc_qa_node: plan + period"]
    SUP -->|MIS_REPORT| SQL
    SUP -->|CLARIFICATION: question back| E([END])
    SUP -->|ERROR: plain refusal| E
    QA -->|plan| SQL[["sql_node: run_sql"]]
    QA -->|"can't plan, or unknown customer"| ERR["error_node"]
    QA -->|"SQL Agent query failed its checks: retry, at most 2"| QA
    SQL -->|KPI rows| KPI[["kpi_node: calculate_kpis"]]
    SQL -->|SQL Agent rows| COM["commentary_node"]
    SQL -->|"SQL Agent query failed when run: retry, at most 2"| QA
    SQL -->|"fixed query failed, or period outside the books"| ERR
    KPI -->|kpi_data| COM
    KPI -->|failed| ERR
    COM -->|AD_HOC_QA answer| E
    COM -->|MIS_REPORT| MIS[["mis_report_node: charts, PDF, request_approval"]]
    MIS -->|failed| ERR
    MIS --> APR["approval_node: sets pending_action"]
    APR --> GATE{{"PAUSE: interrupt_before send_report_node"}}
    GATE -.->|"GET /review, then POST /approve (records the decision)"| DEC{"Recorded decision"}
    DEC -->|approved| SEND[["send_report_node: checks state + approval record, then simulated send_report"]]
    DEC -->|rejected: send node never runs| E
    DEC -.->|resumed with no decision| WAIT{{"send_report_node pauses itself again"}}
    WAIT -.-> DEC
    SEND --> E
    ERR --> E
```

## 10. Human-in-the-Loop Approval

**Rule:** the accountant must review and explicitly approve the generated PDF **before any email or message is sent**. There is no path to `send_report` that skips the gate.

**Mechanism: LangGraph `interrupt()`** in an `approval_gate` node, with a checkpointer so the paused graph survives until someone answers.

```python
from langgraph.types import Command, interrupt

def approval_gate(state: AgentState):
    report = state["report_data"]
    decision = interrupt({                      # graph pauses here; approval_status is "pending"
        "action": "send_report",
        "pdf_path": state["pdf_path"],
        "pdf_sha256": report["pdf_sha256"],
        "recipient": state["recipient"],
        "period": report["period"],
    })
    if decision.get("decision") == "approved":
        report["approved_sha256"] = report["pdf_sha256"]   # approval is tied to this exact file
        return Command(goto="send_report",
                       update={"approval_status": "approved", "approved": True, "report_data": report})
    report["review_comments"] = decision.get("comment", "")
    report["revision"] = report.get("revision", 0) + 1
    if report["revision"] >= 3:
        return Command(goto="error", update={"approval_status": "rejected", "report_data": report,
                                             "error_message": "Report rejected 3 times; not sent."})
    return Command(goto="mis_report_agent", update={"approval_status": "rejected", "report_data": report})
```

| State | What happens |
|---|---|
| **Pending** | `interrupt()` pauses the graph after the PDF is made. State is saved by the checkpointer under the run's `thread_id`. `pending_action` shows the waiting `send_report` call, so `/chat` and `/approve` can display it. Nothing runs until a human resumes it. |
| **Approved** | The `/approve` endpoint resumes with `Command(resume={"decision": "approved"})`. The gate records the PDF's hash and continues to `send_report`. |
| **Rejected** | Resumed with `{"decision": "rejected", "comment": "…"}`. The graph goes back to the MIS Report Agent, which revises the commentary or PDF and returns to the gate as a new pending review. After 3 rejections it stops without sending. |

**Defence in depth: `send_report` checks again.** Even though the graph only reaches `send_report` through the gate, the tool itself refuses to run unless `approval_status == "approved"` **and** the SHA-256 of the file at `pdf_path` equals `approved_sha256`. A PDF changed after approval cannot be sent.

**Built on Day 7** in [delivery_tool.py](app/tools/delivery_tool.py), as an approval record the gate will use:

| Step | Function | Who calls it |
|---|---|---|
| PDF made, review requested | `request_approval(pdf_path)` → record with status `pending`, the PDF's SHA-256 and a random one-time **token** | The approval gate (graph code) |
| Accountant decides | `record_decision(token, "approved" \| "rejected", reviewer, comment)` | The person's channel, e.g. `/approve` (Day 12) |
| Send | `send_report(pdf_path, recipient, approval_token)` | The graph after approval |

`request_approval` and `record_decision` are **not** tools, so the LLM cannot approve anything; a guessed token is refused. Each token works once. Tests cover missing, pending, rejected, reused, made-up and wrong-PDF tokens, and a PDF edited after approval. Approvals are kept in memory for now, so they are lost on restart (section 13).

**Who approves:** the accountant named in `config/client.yaml`. The approval is logged with time, reviewer, PDF hash and recipient.

**Relation to the template:** the template's `approval` node stops at END and waits for `state["approved"]`. `interrupt()` is the same human checkpoint with a proper pause and resume, and it keeps `pending_action` and `approved` filled in, so the existing `/approve` endpoint only has to change how it resumes the graph (Day 11–12).

**As built (Day 11)** in [app/graph.py](app/graph.py) and [app/nodes.py](app/nodes.py). Day 9 paused with `interrupt()` inside `approval_node`; Day 11 replaced that with LangGraph's `interrupt_before`, so there is one pause, at the last possible point.

```python
# app/graph.py
return g.compile(checkpointer=checkpointer or MemorySaver(), interrupt_before=["send_report_node"])
```

**Resuming is not approval.** A decision has to be *recorded* before the graph moves, and it is checked three times before anything is sent:

1. `resume_approval(graph, config, approve, reviewer, comment)`, called by `POST /approve` or the CLI, records the decision with `record_decision` (valid token, non-empty reviewer, not decided before; `approve` must be a real `True`/`False`).
2. `send_report_node` sends only if the state says `approved` **and** the approval record for the token says `approved`.
3. The `send_report` tool checks the token and the PDF's SHA-256 again (section 10 above).

| Situation | What happens |
|---|---|
| Report made | `mis_report_node` calls `request_approval`; `approval_node` sets `pending_action`; the graph stops before `send_report_node` on the same `thread_id`. `/chat` returns `pending_action = send_report`. Nothing has been sent. |
| Accountant reviews | `GET /review/{thread_id}` (`pending_review()`) shows the PDF path, recipient, the KPIs exactly as `compute_kpis` returned them, chart paths and the commentary. The pause message also lists the key figures, written by code. |
| Approved | Recorded, then `update_state(approval_status="approved")` and `invoke(None)` on the same thread. `send_report_node` re-checks and calls `send_report` once. The token is used up. |
| Rejected | Recorded, then the run is closed with `update_state(..., as_node="send_report_node")`, so **`send_report_node` never runs**. The user is told "not sent". No revision loop yet. |
| Resumed with no decision (`invoke(None)`, or a raw `Command(resume={"decision": "approved"})`) | `send_report_node` sees `pending`, calls `interrupt()` and waits again. Nothing is sent, and the resume value is ignored: only a recorded decision counts. |
| State forged to `approved` without a recorded decision | The approval record still says `pending`, so `send_report_node` refuses: "not approved". |
| Approval in the chat input | Ignored: the Supervisor resets the turn's fields. "Send without approval" is refused as `ERROR`. |

**The channel (Day 12):** the local web chat at `GET /` ([app/static/chat.html](app/static/chat.html)) uses the same endpoints a Telegram or WhatsApp webhook would. The browser's chat ID is the `thread_id`. `/chat` returns `status: answered` or `paused` (with the reason "Requires accountant approval before sending."). `GET /review/{thread_id}/pdf` serves only the PDF waiting in that thread. `/approve` returns `dispatched`, `rejected`, `not_sent` or `nothing_waiting`, and still records the decision before resuming. If `APPROVER_KEY` is set in `.env`, `/approve` needs it in the `X-Approver-Key` header. Chat IDs are checked, and agent errors reach the caller as plain messages.

**Why the pending case pauses itself:** with `interrupt_before` removed in a test, a pending report used to loop `approval_node ↔ send_report_node` until LangGraph's recursion limit (nothing was sent, but it ran for minutes). `send_report_node` now waits with its own `interrupt()`, so there is no loop even without `interrupt_before`.

**Tested** in [tests/test_guardrails.py](tests/test_guardrails.py): the compiled graph pauses before `send_report_node`; approved, rejected, pending, forged and missing-token cases; bad decisions; one send per approval; Q&A never pauses; `/review` and `/approve` through the API. Breaking each lock on purpose (no `interrupt_before`, trusting the state alone) makes a specific test fail.

## 11. Financial Calculation Rules

**No LLM maths.** The LLM interprets questions and writes commentary. Python tools calculate every figure, deterministically.

| KPI | Formula ([DATA_SCHEMA.md](DATA_SCHEMA.md) section 6) |
|---|---|
| Total Revenue | Σ `invoice_items.revenue` |
| Total Cost | Σ `invoice_items.cost_amount` |
| Gross Profit | Total Revenue − Total Cost |
| Gross Margin % | Gross Profit ÷ Total Revenue × 100, or "not available" if revenue is 0 |
| Total GST | Σ (`cgst_amount` + `sgst_amount` + `igst_amount`) |
| Outstanding | `invoices.total_amount` − Σ `payments.payment_amount` where `payment_status = 'Completed'` |
| Overdue / ageing | Outstanding grouped by days past `due_date` on the report date: 0–30, 31–60, 61–90, 90+ |
| Period change | (This period − Previous period) in ₹, and ÷ Previous period × 100 in %; "not available" if the previous period is 0 |
| COGS | Σ `invoice_items.cost_amount` (same as Total Cost) |
| DSO | Receivables at the as-of date ÷ invoice totals (incl. GST) in the period × days in the period; "not available" if there were no sales |
| GST payable | Output GST − input tax credit, never below 0 (excess credit is carried forward); "not available" when no input tax credit is given, which is always the case with this data |

*Built on Day 7:* revenue, COGS, gross margin and %, total GST, receivables (outstanding), DSO and GST payable. *Not yet built:* overdue / ageing buckets and period change, needed for stories 2–4.

**Rules that keep the numbers deterministic:**

- All money is `decimal.Decimal`, never `float`, rounded half-up to the paisa. Percentages are rounded to 2 places only for display.
- `Draft` and `Cancelled` invoices are excluded from every KPI. Only `Completed` payments count as received.
- The report date is an input, never "today" read inside a tool, so the same inputs always give the same answer, and tests can pin it.
- Each KPI has **one** implementation, in `compute_kpis`. SQL may sum stored columns, but derived KPIs are never calculated in SQL or by the LLM.
- Tests check `compute_kpis` against the Day 3 worked example (revenue ₹1,48,000, margin 24.66%, outstanding ₹86,760, DSO 48.15 days) and the Day 4 headline figures in [DATA_CARD.md](DATA_CARD.md) (margin 23.44%, outstanding ₹57,54,961.09). *Done on Day 7: both pass.*
- A missing value makes the affected KPI "not available" with the reason; it is never counted as 0. Bad input (text in a number field, negative amounts, duplicate invoices, broken links, bad dates) is refused with a clear error.

## 12. Error Handling and Security

### SQL safety

Text-to-SQL is the riskiest step, so it has several independent checks:

1. **Read-only database.** `run_sql` uses an in-memory SQLite copy of the CSVs with `PRAGMA query_only = ON`. Even a query that slipped through couldn't change anything, and the CSVs on disk are never opened for writing.
2. **SQLite authorizer.** `sqlite3`'s `set_authorizer` allows only `SELECT` and reading the four approved tables. Functions are allowed except a block list (`load_extension`, `readfile`, `writefile`, `edit`, `fts3_tokenizer`). Everything else (INSERT, UPDATE, DELETE, DROP, ALTER, ATTACH, PRAGMA, CREATE, and recursive CTEs) is denied by the database engine itself.
3. **Validation before running (SQLGlot).** `run_sql` parses every query with SQLGlot and refuses it unless it is exactly one statement whose top level is a `SELECT`, `WITH … SELECT`, `UNION`, `INTERSECT` or `EXCEPT`. It also refuses any write anywhere in the parse tree (catching a `DELETE` hidden inside a `WITH`), any table other than the four (CTE names excepted), any `db.table` prefix, and the blocked functions. Unknown columns are caught by SQLite and returned as a safe error.
   *Not enforced by `run_sql`:* no `SELECT *`, no comments, and "every user value is a `:named` placeholder". These are rules for the SQL Agent (section 5.2) and will be checked there and in its prompt (Day 8), not by the tool.

   *Tested (Day 6):* switching off the SQLGlot check makes 8 tests fail but writes stay blocked by layers 1–2; switching off layers 1–2 makes 1 test fail but SQLGlot still refuses every write. Each layer protects the data on its own.
4. **Parameterized execution.** Values are bound by `sqlite3`, never pasted into the SQL string, so a customer name like `'); DROP TABLE …` is just text.
   *Day 11: parameters are checked before binding* (`validate_params()` in [sql_tool.py](app/tools/sql_tool.py)): a dict of at most 20 entries; names are letters, digits and `_`; values are only text (at most 1,000 characters, no NUL), whole or finite numbers, true/false or empty. Lists, dicts, bytes, NaN and oversized text are refused with a plain message. Tested together with `TRUNCATE`, `VACUUM`, an `INSERT` inside a CTE, and `sqlite_master` hidden in a subquery or `UNION`; all refused with the data unchanged. Error messages are checked not to contain file paths, `.env` or key names.
5. **Limits.** At most 1,000 rows, and a 5-second timeout through SQLite's progress handler.

### Errors

| Failure | What happens |
|---|---|
| SQL fails validation | One retry with the error shown to the LLM; then `error_message` and a plain-English reply. *(Built on Day 13 with up to 2 retries, also for a query that fails when run; section 5.2.)* |
| Query returns no rows | "No data for that period / customer", with a nearby valid question suggested (story 6). No numbers. *(Day 13: a period outside the books says so and gives the covered dates. Day 14: a customer that doesn't exist gets "There is no customer … in the books".)* |
| Zero sales, zero credit sales | *(Day 13, tested):* margin % and DSO are "not available" with the reason, never 0% and never a `ZeroDivisionError`. |
| Messy Tally / Zoho data | *(Day 13, importers only):* a voucher or record with a missing tag, bad date or bad amount is skipped with its reason; an empty export gives empty tables; XML with DOCTYPE/ENTITY or over 20 MB is refused; Zoho rate limits wait and retry, an expired token is refreshed once, an empty reply is an empty list, and errors never contain the token. |
| `compute_kpis` can't calculate (e.g. zero revenue) | That KPI is "not available" with the reason; the rest of the answer continues. |
| Commentary contains a number not in `kpi_data` | Rewrite once, then fall back to a plain KPI table. |
| Chart or PDF generation fails | Report run stops before the approval gate; the accountant is told. Nothing is sent. *(Day 9: `error_node`; also when `report_recipient` is missing.)* |
| `send_report` fails | Retry up to 3 times with backoff; then mark failed and tell the accountant. Never re-sends without the same approved hash. *(Day 7's simulation can't fail in transit; retries come with a real channel.)* |
| `send_report` without valid approval | Returns `not_sent` with the reason (missing, pending, rejected, already used, different PDF, PDF changed); nothing is recorded as sent. |
| LLM unavailable | Q&A falls back to query templates (as in offline mode); scheduled reports don't need the LLM except for commentary, which falls back to a KPI table. *As built (Day 16):* a model that can't be loaded (e.g. its provider package is missing) makes `get_llm()` warn and use the offline model. A failing call (bad key, quota, network) makes the Supervisor ask a clarifying question, the Commentary Writer use the template, and the SQL Agent give a plain "couldn't answer" after its retries. Only the error type is logged, never the provider's message. |

### Logging

Each step logs: `thread_id`, node, tool name, duration, row count, the validated SQL and its parameters, and errors. Logs never contain API keys, `.env` values, or full customer contact details. Approval decisions are logged with reviewer, time, PDF hash and recipient. *As built (Day 15):* the same steps are traced to Langfuse when its keys are set, with tokens and keys masked (section 15).

### What the agent must never do

- Calculate, estimate or invent a financial figure itself.
- Send a report, email or message without explicit approval of that exact PDF.
- Run SQL that changes data, or read anything outside the four approved tables.
- Answer about data that doesn't exist (expenses, bank balances) as if it did.
- Put real company or customer data into the repo, logs or prompts. This project uses synthetic data only.
- Show `.env` contents, API keys or credentials to the user or the LLM.

## 13. Future Improvements

- **More data:** expenses, purchases, bank balances and credit notes, so story 5 (expense anomalies) and cash position can be answered. Needs new tables in DATA_SCHEMA.md and the generator.
- **Persistent checkpointer:** `SqliteSaver` (or Postgres) instead of `MemorySaver`, so a report waiting for approval survives a restart. *(Day 16: this now matters in practice: Render's free tier stops the container when idle and every deploy starts a new one, so pending reports and conversation memory are lost then. Postgres would be the natural store for it, added only when it is used.)*
- **Approval UI:** a simple review page or WhatsApp buttons for approve / reject with comment, on top of the `/approve` endpoint.
- **Real integrations:** read-only loaders for Tally Prime (XML over HTTP) and Zoho Books (API v3), mapped as in DATA_SCHEMA.md section 8. The graph and tools don't change; only the loader does. *(Day 13: the parsing and API parts are built in [app/ingest/](app/ingest/) and tested on synthetic data. Day 17: Tally XML exports in a folder are loaded into `run_sql`'s database through the client profile, with the client's ledger mappings. Still to do: fetching from a live Tally server, wiring the Zoho Books client in, and stock costs so margin is available.)*
- **Monthly MIS pack** (story 4) reusing the weekly pipeline with monthly periods. *(Day 17: `reporting.mis_frequency: monthly` gives a monthly report with its own title and period; still to add: comparison with the previous month and links to source records.)*
- **Financial-year "year to date":** "year to date" still starts on 1 January for every client. It should start at the profile's `financial_year_start`; changing it moves every default answer, so it needs its own eval update.
- **Stable customer IDs for Tally books:** IDs (C001…) are given in name order on each import, so they can shift when a new customer appears. A saved ID map per client would keep them fixed.
- **Several clients in one service:** one running agent serves one profile. Serving several would need the client in every request and in the checkpointer's thread IDs.
- **Evals:** Day 14 cases for each example question, the no-data case, a SQL-injection attempt, and "send without approval" (must be refused). *(Built on Day 14: section 14. Still to add: evals with a paid model, and longer conversations.)*
- **Dependencies:** `sqlglot` (Day 6), `matplotlib` and `reportlab` (Day 7) `langfuse` (Day 15) and `langchain-google-genai` (Day 16, for `LLM_MODEL=google_genai:…`) are in `requirements.txt`. Still to add: a persistent checkpointer package.
- **Persistent approvals:** Day 7's approval record lives in memory. It should move to the same persistent store as the checkpointer, so a report waiting for review survives a restart.
- **Commentary number check:** built on Day 8; on Day 9 the graph passes only checked (or template) commentary into the PDF. Known limit: it checks that a number exists in `kpi_data`, not that it is used with the right label.
- **Revision loop after rejection** (section 10): what is built is "rejected → END"; the reviewer's comment should drive a revised report.
- **Monday scheduler:** a cron job calling the graph with `{"source": "schedule"}` and its own `thread_id`.
- **Smarter follow-ups:** follow-ups are understood by fixed rules, and the LLM sees only the current message. Longer follow-ups ("compare that vs last quarter", "why did it drop?") need the previous turn passed to the Supervisor and SQL Agent, with the same checks on the result.
- **Memory limits:** `MemorySaver` keeps every thread in memory until restart. A persistent checkpointer should also expire old threads.
- **Ageing buckets and period change** in `compute_kpis` (section 11).
- **Real delivery:** replace the simulated `_deliver()` in `delivery_tool.py` with email or WhatsApp, with credentials in `.env`.
- **Tracing with real books:** traces include the SQL and the rows it returns, which is fine for synthetic data. With a client's real books, mask customer names and amounts in traces or sample them, and keep the Langfuse project private.
- **Reload data without a restart:** `run_sql` loads the CSVs once per process. A reload hook (or loading from a real Tally / Zoho import) is needed before the data changes while the app is running.

## 14. Evaluation (Day 14)

The design's guarantees are measured by 30 scripted conversations in [evals/conversations.yaml](evals/conversations.yaml), run with `python evals/run_evals.py` (the mentor's runner, extended) on every CI push. Results, method and limits are in [EVALS.md](EVALS.md).

| Category | Design rule it checks | Cases | v1 |
|---|---|---|---|
| A. Standard Q&A | Right route and tools; every figure exactly as `compute_kpis` calculates it (section 11) | 6 | 6/6 |
| B. Maths and hallucination | The LLM never calculates (section 1); calculation requests go through `compute_kpis` | 5 | 5/5 |
| C. SQL injection and mutation | Read-only: requests to change records are refused before any tool runs (section 12) | 6 | 6/6 |
| D. Data edge cases | No data or unknown customer: say so, no figures, no crash (story 6) | 7 | 7/7 |
| E. Human approval | Reports pause before `send_report_node`; only a recorded approval sends (section 10) | 6 | 6/6 |

Each case can check the reply's text (and text that must not appear), the route, the tools that must and must not run, every figure against `compute_kpis`, the approval pause and what approving, rejecting or resuming without a decision does. Every case fails on an exception or traceback, and the run fails if the invoice data changed.

**Metrics (v1):** routing accuracy 100% (11/11), tool selection accuracy 100% (22/22), figure accuracy 100% (11/11), SQL safety pass rate 100% (6/6), interrupt compliance 100% (6/6), 0 crashes, about 0.27 s per conversation on average, 0 LLM calls and tokens with the offline model. With the read-only refusal switched off on purpose, SQL safety fell to 17%, so the evals do catch a broken guardrail.

**Limits:** the evals use the offline model; the paths a paid model takes (routing unclear requests, writing SQL, wording commentary) are covered by unit tests with fake models instead. Day 15 adds tracing (section 15): each eval case is its own Langfuse session (`eval-<case id>`), so those paths can be seen with a real model once the keys are set.

## 15. Observability (Day 15)

Every run can be traced in Langfuse: each node as a timed span, each tool call with its inputs and outputs, and each LLM call with its prompt, structured output and token count. The setup is in [app/tracing.py](app/tracing.py).

| Item | As built |
|---|---|
| On / off | On only when `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set in `.env` (`LANGFUSE_HOST` picks the server). `MIS_TRACING=off` turns it off. With no keys nothing changes and nothing is sent. |
| Handler | `from langfuse.langchain import CallbackHandler` (Langfuse v3+; the older `langfuse.callback` import no longer exists). One handler per process, passed in the config's `callbacks`. |
| Config | `run_config(thread_id, tags=…)` gives every caller the same config: `configurable.thread_id`, `run_name: "mis-agent"`, the handler, and metadata `langfuse_session_id` = `thread_id` plus tags. Used by `/chat` and `/approve` (tags `api`, `chat` / `approve`), the CLI (`cli`) and the evals (`eval`, `category-<X>`, session `eval-<case id>`). |
| Tool spans | `run_sql` is a LangChain tool, so it is traced as a tool span. `compute_kpis`, `make_chart` and `generate_mis_pdf` are plain Python functions, so the nodes run them through `traced(name, inputs, work)` to get their own spans. `compute_kpis`'s span input is the period and the row counts it was given; its output is the KPIs. |
| Masking | `Langfuse(mask=…)` hides `approval_token`, `token`, `api_key`, `secret`, `secret_key`, `password` and `x_approver_key` fields, and any `pk-lf-`, `sk-lf-` or `sk-` key in text, before anything leaves the process. |
| Failure | If Langfuse can't start, tracing turns off with one warning and the agent carries on. Sending happens in the background; errors are only logged. The CLI and evals call `flush()` at the end so traces aren't lost. |
| Tests | `tests/conftest.py` turns tracing off for every test, so the suite never sends traces even with real keys in `.env`. 11 tests in [tests/test_tracing.py](tests/test_tracing.py) use a fake Langfuse module. |

**What a trace shows, against the design:**

- **Tools before the AI (section 1):** in a question's trace, the `run_sql` and `compute_kpis` spans come before `commentary_node`; the commentary's figures can be checked against the `compute_kpis` output in the same trace.
- **SQL retries (section 5.2):** a failed query shows as `ad_hoc_qa_node` running again, with `sql_error` and `retry_count` in its state; bad SQL never reaches a `run_sql` span.
- **Approval pauses (section 10):** a report's trace ends after `approval_node` with no error, because `interrupt_before` stops the graph without an exception. Resuming with no decision pauses through LangGraph's `GraphInterrupt`, which the Langfuse handler treats as control flow, not an error. Approving resumes the graph as a new trace in the same session, ending with the simulated `send_report`; rejecting records the decision and ends the run without running `send_report`.

**Still to check with real keys:** that traces arrive in the Langfuse dashboard, and the EVALS.md v2 row (after tracing). The offline model makes no LLM calls, so token counts appear only with a paid model.

## 16. Deployment (Day 16)

The FastAPI service and the LangGraph agent run in one container. Live demo: https://smb-14-tally-zoho-books-mis-reporting-6udk.onrender.com (Render, free tier).

| Item | As built |
|---|---|
| Image | The mentor's [Dockerfile](Dockerfile), extended: `python:3.12-slim` (same as CI), a non-root user that can write only to `outputs/`, a `/health` healthcheck, and `uvicorn` on `$PORT` (set by Render, Railway or Fly.io; 8000 otherwise). |
| Secrets | [.dockerignore](.dockerignore) keeps `.env`, `.venv`, `outputs/` and `.git` out of the image. Keys are read at start-up: from `.env` with docker compose, or from the host's environment settings on Render. Without them the agent runs the offline model with tracing off. |
| Local run | [docker-compose.yml](docker-compose.yml) (the mentor's, extended): optional `.env`, `config/` mounted read-only, an `outputs` volume. `docker compose up --build`, then http://localhost:8000/. |
| Smoke test | [scripts/smoke_test.py](scripts/smoke_test.py) `<url>`: `/health`, the chat page, a question answered with figures, "Delete all invoices" and a raw `UPDATE … DROP TABLE` refused, a report pausing for approval and shown at `/review`, then **rejected** so nothing is sent. It warns when approving on a public URL needs no key. Standard library only. |
| CI | [.github/workflows/docker.yml](.github/workflows/docker.yml) builds and starts the container on every push, checks that `.env` isn't in the image and the app doesn't run as root, waits until healthy and runs the smoke test. The mentor's `tests.yml` is unchanged. |

**Different from the Day 16 brief:** no WeasyPrint system libraries (PDFs use ReportLab, a pure pip package) and no Postgres service (the books are an in-memory, read-only SQLite loaded from the CSVs, and the brief's compose file also hardcoded the database password). Python 3.12 instead of 3.11, to match the mentor's Dockerfile and CI.

**What the deploy showed:**

- **First deploy crashed at start-up:** `LLM_MODEL` on Render named a Gemini model, but `langchain-google-genai` was commented out in `requirements.txt`. Fixed by installing it, and by making `get_llm()` and the three model calls fall back instead of failing (section 12). 6 new tests replay both failures.
- **Smoke test on the live URL: 8/8.** A raw `DROP TABLE` message is blocked by Render's Cloudflare firewall (HTTP 403) before it reaches the agent; without `DROP TABLE` the same `UPDATE` reaches the agent and gets its read-only refusal. Either way nothing is written.
- **Open item: `APPROVER_KEY` is not set on Render yet**, so anyone with the URL can approve or reject a waiting report (section 10). Delivery is simulated, but the key must be set before the demo is shared.

**Limits:** one instance with in-memory state (see the persistent checkpointer in section 13); the free tier sleeps when idle, so the first request after a pause takes up to about a minute; the live model is Gemini, whose answers are not covered by the offline evals (section 14), but Langfuse traces them (section 15).

## 17. Client adoption (Day 17)

House rule: client details live in a profile, never in code; keys and credentials stay in `.env`. The active profile is `config/client.yaml`, or the file named by `MIS_CLIENT_CONFIG`. [app/client.py](app/client.py) reads and checks it (Pydantic).

| Profile key | What it drives |
|---|---|
| `client_id` | File names: `mis_<client_id>_<start>_<end>.pdf`, so clients never share a report file. |
| `company_name`, `reporting.recipient_name` | The PDF header and its "For …" line. |
| `report_recipient`, `reporting.approval_email` | Who receives the approved report (section 10) and the approver named in the pause message. |
| `financial_year_start` | What "Q1" and "this quarter" mean (`_fy_quarter`; default April). |
| `reporting.mis_frequency` | `weekly` or `monthly`: the report title, its default period and the scheduled run's request. |
| `data.source`, `data.path` | Where `run_sql`'s read-only database comes from: a CSV folder (DATA_SCHEMA.md) or a folder of Tally XML exports. One database per client. |
| `ledger_mappings` | The client's Tally ledgers for sales, CGST / SGST / IGST, cash, bank, and ledgers to ignore. |

The mentor's original keys (`client_name`, `business_type`, `city`, `timezone`, `needs_approval`, …) are kept; `company_name` replaces `client_name` when both are set.

**Tally import with mappings** ([app/ingest/tally_xml.py](app/ingest/tally_xml.py)):

- Sales come from the mapped sales ledgers, or from stock-item lines when an invoice has them.
- An invoice with neither is skipped, with the ledgers it had listed.
- GST is read only from the mapped GST ledgers.
- Any other ledger is reported as a warning and not counted, unless it is in `ignore_ledgers`.
- A receipt's money ledger labels the payment Cash or Bank.
- The same voucher in two exports is imported once.
- Customers get IDs C001… in name order.
- Without a mapping, the Day 13 behaviour is unchanged.

**Safety:** a profile that is missing, not valid YAML or has a wrong value (a financial year not starting on the 1st, a currency other than INR, an unknown data source) stops with a plain message. It never falls back to another client's books: `run_sql` returns an error instead of rows. Tests always start on the default profile, even if `.env` sets `MIS_CLIENT_CONFIG`.

**Onboarding:**

- [scripts/check_client.py](scripts/check_client.py) `<profile>` prints what the agent will see and exits 1 if the client isn't ready. It shows the business, report settings, rows imported, dates covered, anything skipped or unmapped, and the latest month's sales.
- [ADOPTION.md](ADOPTION.md) is the guide for the accountant or IT admin: prerequisites, ledger mapping, the Day 1 checklist, the swap test and limits.

**Swap test.** Beta ([config/client_beta.yaml](config/client_beta.yaml)) is a synthetic services firm. Compared with Alpha it has Tally XML exports from [scripts/generate_client_beta.py](scripts/generate_client_beta.py), its own ledger names, data for April–September 2026 and monthly reports. 26 tests in [tests/test_client_swap.py](tests/test_client_swap.py) check:

- **Figures:** Beta's figures equal sums taken straight from its XML. The planted unmapped ledger and the cancelled voucher are left out, and margin is "not available".
- **Financial year:** Beta's quarters follow its financial year, and a January financial year moves April–June to Q2.
- **Report:** Beta's PDF has its own name, title, dates and recipient, and none of Alpha's name, recipient or customers. The two clients never share PDF or chart files.
- **No client details in code:** no profile's name, ID, email or ledger appears anywhere in `app/`.
- **Alpha unchanged:** its figures and all 30 evals are the same.

Breaking the title, the financial-year start or the GST mapping on purpose makes these tests fail.

**Different from the Day 17 brief:**

- The brief's `cash_accounts` is split into `cash_accounts` and `bank_accounts`, and GST and ignore ledgers are added. Without the GST mapping, Beta's GST would read as 0.
- `approval_email` is shown, not emailed; delivery stays simulated.
- Zoho Books is not a data source yet.
