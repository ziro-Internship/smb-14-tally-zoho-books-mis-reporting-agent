# Agent design (Day 5)

> Design document. Tools are built on Days 6–7, prompts and model on Day 8, the graph on Days 9–11 and the API on Day 12. All data is synthetic ([DATA_CARD.md](DATA_CARD.md)).
>
> **Built so far:** all five tools, registered in `TOOLS`: `run_sql` (Day 6, [sql_tool.py](app/tools/sql_tool.py)), and `compute_kpis`, `make_chart`, `generate_mis_pdf` and a **simulated** `send_report` with its approval record (Day 7, [kpi_tool.py](app/tools/kpi_tool.py), [chart_tool.py](app/tools/chart_tool.py), [report_tool.py](app/tools/report_tool.py), [delivery_tool.py](app/tools/delivery_tool.py)). The full suite has 112 passing tests. The supervisor graph, agents, prompts and `interrupt()` gate are still design (Days 8–12).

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
| Control | Approval gate (`interrupt()`), Send step | No |

**How it fits the existing code (mentor's template):**

- `app/graph.py` today has `agent → approval → tools`. The supervisor graph **keeps the same idea**: risky tools stop at an approval node first. The `approval` node becomes the HITL gate in front of `send_report`.
- `app/state.py`'s `AgentState` is **extended**, not replaced. `messages`, `pending_action` and `approved` stay, so `app/api.py`'s `/chat` and `/approve` endpoints keep working.
- `app/tools/__init__.py`'s `TOOLS` and `NEEDS_APPROVAL` stay the place where tools are registered. `send_report` joins `NEEDS_APPROVAL` alongside the template's `send_message`, and `config/client.yaml` lists it under `needs_approval`.
- `app/llm.py`'s `OfflineLLM` stays. In offline mode the SQL Agent uses query templates only (section 5.2), so tests and evals still run without an API key.
- The `MemorySaver` checkpointer is kept for tests. For real scheduled reports, which may wait days for approval, a persistent checkpointer (e.g. `SqliteSaver`) is needed (section 13).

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

## 5. Worker Agents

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

### 5.3 Data Analysis Agent

**Job:** turn rows into checked numbers. **No LLM call.**

- Calls `compute_kpis(sql_results, metrics, period)` and stores the result in `kpi_data`.
- Checks the result is usable: empty results become an explicit "no data" result (story 6), and a division by zero, e.g. margin on zero revenue, becomes "not available" instead of 0%.
- Never rounds, estimates or "fills in" a number. If something can't be calculated, `kpi_data` says so and the Commentary Agent passes that on.

### 5.4 MIS Report Agent

**Job:** assemble the weekly MIS report. No LLM call.

- Builds `report_data`: period, section order and the KPI table from `kpi_data`. Must-have KPIs: sales, gross margin, GST, receivables ageing. Cash position is marked "not available" until bank data exists.
- Calls `make_chart` for each chart (daily sales, top customers by margin, ageing buckets) and stores the paths in `chart_paths`.
- Asks the Commentary Agent for the narrative, then calls `generate_mis_pdf` and stores `pdf_path`.
- On a **rejected** report, it reads the reviewer's comment from `report_data["review_comments"]`, regenerates the commentary and/or PDF, increases `report_data["revision"]`, and goes back to the approval gate. After **3 rejections** it stops and sets `error_message`.

### 5.5 Commentary Agent (also the Response Generator)

**Job:** explain numbers in plain English. It is the only worker that writes free text for the user.

- **Input:** `kpi_data` only (plus the question). It never sees the raw database.
- **Output:** a short answer for Q&A, or 3–6 sentences of commentary for the MIS report. "Why" is explained only through what the tools found, e.g. "sales fell 12%, mostly because Customer X ordered ₹4.2 L less" ([PROBLEM.md](PROBLEM.md) story 4).
- **No invented numbers:** every number in the text must appear in `kpi_data`. A post-check extracts the numbers from the draft and compares them with `kpi_data`. If any number isn't found, the draft is rejected and rewritten once; if it fails again, the answer falls back to a plain KPI table with no commentary.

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

## 8. Scheduled MIS Workflow

```
Schedule trigger → Supervisor → Data Collection → run_sql → compute_kpis → make_chart
                → Commentary Agent → generate_mis_pdf → Human approval (interrupt) → send_report → END
```

1. **Trigger:** an external scheduler (cron, Windows Task Scheduler, or a job calling the API) starts the graph every Monday at 07:00 Asia/Kolkata (`config/client.yaml` timezone) with `source = "schedule"` and `user_query = "weekly MIS for <ISO week>"`. Each run gets its own `thread_id`, e.g. `mis-2025-W14`, so a paused run can be resumed later.
2. **Supervisor** → `task_type = "mis_report"`.
3. **Data Collection** fills the fixed report queries for this week and last week, and **`run_sql`** runs them.
4. **Data Analysis** → **`compute_kpis`**: sales, gross profit and margin, GST, receivables ageing and week-on-week change.
5. **MIS Report Agent** → **`make_chart`** for each chart.
6. **Commentary Agent** writes the narrative from `kpi_data`.
7. **MIS Report Agent** → **`generate_mis_pdf`** → `pdf_path` and its SHA-256.
8. **Approval gate** pauses the graph with `interrupt()` and waits for the accountant (section 10).
9. **Approved** → **`send_report`** to `recipient` → END. **Rejected** → back to step 6/7 with the reviewer's comment.

Target from [PROBLEM.md](PROBLEM.md): the report is ready for review by 09:00 Monday.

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
5. **Limits.** At most 1,000 rows, and a 5-second timeout through SQLite's progress handler.

### Errors

| Failure | What happens |
|---|---|
| SQL fails validation | One retry with the error shown to the LLM; then `error_message` and a plain-English reply. |
| Query returns no rows | "No data for that period / customer", with a nearby valid question suggested (story 6). No numbers. |
| `compute_kpis` can't calculate (e.g. zero revenue) | That KPI is "not available" with the reason; the rest of the answer continues. |
| Commentary contains a number not in `kpi_data` | Rewrite once, then fall back to a plain KPI table. |
| Chart or PDF generation fails | Report run stops before the approval gate; the accountant is told. Nothing is sent. |
| `send_report` fails | Retry up to 3 times with backoff; then mark failed and tell the accountant. Never re-sends without the same approved hash. *(Day 7's simulation can't fail in transit; retries come with a real channel.)* |
| `send_report` without valid approval | Returns `not_sent` with the reason (missing, pending, rejected, already used, different PDF, PDF changed); nothing is recorded as sent. |
| LLM unavailable | Q&A falls back to query templates (as in offline mode); scheduled reports don't need the LLM except for commentary, which falls back to a KPI table. |

### Logging

Each step logs: `thread_id`, node, tool name, duration, row count, the validated SQL and its parameters, and errors. Logs never contain API keys, `.env` values, or full customer contact details. Approval decisions are logged with reviewer, time, PDF hash and recipient. Day 15 can send the same traces to Langfuse (keys already in `.env.example`).

### What the agent must never do

- Calculate, estimate or invent a financial figure itself.
- Send a report, email or message without explicit approval of that exact PDF.
- Run SQL that changes data, or read anything outside the four approved tables.
- Answer about data that doesn't exist (expenses, bank balances) as if it did.
- Put real company or customer data into the repo, logs or prompts. This project uses synthetic data only.
- Show `.env` contents, API keys or credentials to the user or the LLM.

## 13. Future Improvements

- **More data:** expenses, purchases, bank balances and credit notes, so story 5 (expense anomalies) and cash position can be answered. Needs new tables in DATA_SCHEMA.md and the generator.
- **Persistent checkpointer:** `SqliteSaver` (or Postgres) instead of `MemorySaver`, so a report waiting for approval survives a restart.
- **Approval UI:** a simple review page or WhatsApp buttons for approve / reject with comment, on top of the `/approve` endpoint.
- **Real integrations:** read-only loaders for Tally Prime (XML over HTTP) and Zoho Books (API v3), mapped as in DATA_SCHEMA.md section 8. The graph and tools don't change; only the loader does.
- **Monthly MIS pack** (story 4) reusing the weekly pipeline with monthly periods.
- **Evals:** Day 14 cases for each example question, the no-data case, a SQL-injection attempt, and "send without approval" (must be refused).
- **Dependencies:** `sqlglot` (Day 6), `matplotlib` and `reportlab` (Day 7) are in `requirements.txt`. Still to add: a persistent checkpointer package.
- **Persistent approvals:** Day 7's approval record lives in memory. It should move to the same persistent store as the checkpointer, so a report waiting for review survives a restart.
- **Commentary number check:** the summary passed to `generate_mis_pdf` is not yet checked; the check that every number in it appears in `kpi_data` (section 5.5) is still to build.
- **Ageing buckets and period change** in `compute_kpis` (section 11).
- **Real delivery:** replace the simulated `_deliver()` in `delivery_tool.py` with email or WhatsApp, with credentials in `.env`.
- **Reload data without a restart:** `run_sql` loads the CSVs once per process. A reload hook (or loading from a real Tally / Zoho import) is needed before the data changes while the app is running.
