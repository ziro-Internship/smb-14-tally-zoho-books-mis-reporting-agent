# SMB-14 · Tally / Zoho Books MIS Reporting Agent

> Answers small business owners' questions about their Tally / Zoho Books data in plain English and sends MIS reports automatically. Every number is calculated by tested Python tools.

Built in the **Ziro.digital 20-Day Agent Internship**. Live demo: https://smb-14-tally-zoho-books-mis-reporting-6udk.onrender.com

## Who uses it
**Problem.** Owners, founders and operations or finance heads of Indian small businesses (₹2–50 Cr turnover) keep their books in Tally Prime or Zoho Books. The data is there, but getting answers out of it depends on the accountant:
- A simple question like "Which customer gave the highest margin this quarter?" takes 2–5 days.
- Weekly MIS reports are built by hand in Excel (4–8 hours each time), often arrive late and contain copy-paste errors.
- Overdue payments and cash problems are spotted too late.

**Solution.** This agent answers those questions in plain English in seconds, and prepares the MIS report for the accountant to approve before it's sent. Python tools calculate every number; the AI only routes requests and writes the commentary. Full detail in [PROBLEM.md](PROBLEM.md).

## What it does
- **Answers financial questions in plain language:** sales, cost of goods, gross margin, GST, receivables and DSO, for any period, customer or quarter of the client's financial year. It also answers the top customers by margin or revenue, and follow-ups such as "what about last month?".
- **Builds the MIS report,** weekly or monthly, as a PDF with key figures, charts and checked commentary. **It is never sent until the accountant approves that exact PDF.**
- **Says what it doesn't know:**
  - a period outside the books, an unknown customer or missing data gets a plain "no data" or "not available", never a guess or a 0;
  - requests to change the books are refused.
- **Works for any business from a config file:** company, recipients, financial year, report frequency, the client's Tally ledger names and where its books are ([ADOPTION.md](ADOPTION.md)).

Not built yet: expenses, payables, cash position, overdue ageing and period-on-period comparison. The data for these isn't in the books yet ([PROBLEM.md](PROBLEM.md) has the status of each user story).

What was built each day, with the checks behind it: [PROGRESS.md](PROGRESS.md).

## How it works
One LangGraph graph with a supervisor. Tools do every number; the LLM only routes unclear requests, writes SQL for unusual questions (checked before it runs) and writes commentary (checked after). Reports stop at a human approval gate. Full design: [DESIGN.md](DESIGN.md).

```mermaid
flowchart TD
    U(["Owner or accountant<br/>web chat · API · CLI"]) --> SUP
    SCH(["Scheduler<br/>source = schedule"]) --> SUP
    SUP{"Supervisor<br/>fixed rules first, LLM only if unclear<br/>validated RoutingDecision"}
    SUP -->|"CLARIFICATION / ERROR"| ASK(["Asks a question or refuses"])
    SUP -->|"AD_HOC_QA"| QA["Ad-hoc questions<br/>fixed plan, or Text-to-SQL agent"]
    SUP -->|"MIS_REPORT"| SQL
    QA -->|"query refused by SQLGlot<br/>at most 2 retries"| QA
    QA --> SQL
    SQL -->|"query fails when run"| QA
    subgraph MATH["Math guardrail: Python calculates every number"]
        SQL["run_sql<br/>one read-only SELECT, bound parameters"]
        DB[("Client books<br/>read-only SQLite<br/>from CSV or Tally XML")]
        KPI["compute_kpis<br/>Decimal, exact to the paisa"]
        SQL --- DB
    end
    SQL -->|"KPI questions, reports"| KPI
    SQL -->|"row questions"| COM
    KPI --> COM["Commentary Writer, LLM<br/>words only: every number is checked,<br/>else a fixed template is used"]
    COM -->|"question"| ANS(["Answer<br/>figures written by code"])
    COM -->|"MIS report"| MIS["make_chart + generate_mis_pdf"]
    MIS --> APP["approval_node<br/>PDF, KPIs and commentary saved"]
    APP --> GATE{{"HITL gate<br/>interrupt_before send_report_node"}}
    GATE -->|"accountant approves via /approve"| SEND["send_report<br/>only with the one-time approval<br/>for this exact PDF"]
    GATE -->|"rejects"| STOP(["Not sent"])
```

**Supervisor routing.** Every request goes to the Supervisor first. It sorts the request into one of four types:

| Type | Example | Where it goes |
|---|---|---|
| `AD_HOC_QA` | "Top 5 customers by gross margin" | The ad-hoc Q&A path |
| `MIS_REPORT` | "Generate the weekly MIS report", or a scheduled run | The report path |
| `CLARIFICATION` | "hmm, the thing?" | Asks a question back |
| `ERROR` | "Delete November's invoices", "send it without approval" | Refuses |

Clear requests are routed by fixed rules, so the same question always goes the same way. The LLM is asked only when the rules can't decide. Any step that fails ends in `error_node` with a plain message.

**Schema validation at every step:**

| What is checked | How |
|---|---|
| Every LLM output: routing decision, SQL plan, commentary | A Pydantic model. Invalid output means asking, retrying or using the template, never using it as is. |
| Every query | SQLGlot allows one read-only `SELECT` on the four tables. |
| The database itself | Refuses writes. |
| Query parameters | Plain text or numbers only. |
| The client profile | Checked before any data is loaded ([app/client.py](app/client.py)). |

**Math guardrail.** Each number in an answer comes from one place:

| Step | Who does it |
|---|---|
| Fetching rows | `run_sql` |
| Every calculation: sales, COGS, margin, GST, receivables, DSO | `compute_kpis`, in Python with exact decimals |
| Putting the figures into the answer | Code |
| Commentary wording | The LLM, as words only. Any number in a draft that isn't in the tool results fails the check, and a fixed template is used instead. |

**Human approval gate.** The graph is compiled with `interrupt_before=["send_report_node"]`, so every report pauses there. The accountant reviews it (`GET /review/{thread_id}` or the chat page) and decides through `/approve`. `send_report` checks a one-time approval record for that exact, unchanged PDF, and no agent can approve. Delivery is simulated for now.

## Run it
**Quickstart (Docker):**
```bash
git clone https://github.com/ziro-Internship/smb-14-tally-zoho-books-mis-reporting-agent.git
cd smb-14-tally-zoho-books-mis-reporting-agent
cp .env.example .env            # Windows: copy .env.example .env. Keys are optional (offline without)
# config/client.yaml is ready for the synthetic demo company; for your own, see ADOPTION.md
docker compose up --build       # then open http://localhost:8000/
pytest evals/                   # the 30 eval conversations (needs: pip install -r requirements.txt)
```

Try in the chat:
- "Which customers gave the highest gross margin this quarter?"
- "What was revenue in November?"
- "How much does C022 owe?"
- "Delete all invoices from November" (refused)
- "Generate the weekly MIS report" (the report pauses for you to approve or reject)

**Without Docker:**
```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env            # add your model + key (optional: works offline without)
python scripts/generate_data.py --rows 200
python -m app.graph             # chat in the terminal
uvicorn app.api:app --reload    # or run the API on http://localhost:8000
```

In `.env`:
- `LLM_MODEL` with its key picks the model. Without it, the agent runs offline on fixed rules.
- The `LANGFUSE_*` keys turn on tracing.
- `APPROVER_KEY` limits who can approve reports.

Another client: `MIS_CLIENT_CONFIG=config/client_beta.yaml`.

## Tests and evals
```bash
pytest -q                       # everything: 413 tests in tests/ and the 32 eval tests
pytest evals/                   # the 30 eval conversations (offline model) + "the books never change"
python evals/run_evals.py       # the same cases with pass rate and metrics; writes evals/report.md
python scripts/smoke_test.py <url>          # check a running deployment
python scripts/check_client.py <profile>    # check a client profile and its books
```
**Evals: 30/30 (100%, target ≥ 90%).** The cases cover standard questions, maths requests, attempts to change the data, missing data and the approval flow. Routing, tool choice, figures, SQL safety and approval pauses are each 100%, with 0 crashes. Details in [EVALS.md](EVALS.md).

CI runs the tests and evals on every push, and builds and smoke-tests the container.

## Deploy
```bash
docker compose up --build
```
Live demo: https://smb-14-tally-zoho-books-mis-reporting-6udk.onrender.com · Demo video: <link>

On a public host, set `APPROVER_KEY` in the host's secret settings, so only the accountant can approve reports.

## Repo map
| Path | What | Day |
|---|---|---|
| `PROBLEM.md` | Users, pain, user stories | 2 |
| `DATA_SCHEMA.md` | Tables, fields, sample rows | 3 |
| `scripts/generate_data.py`, `data/`, `DATA_CARD.md` | Synthetic data | 4 |
| `DESIGN.md` | Graph diagram, state, tools, approvals | 5 |
| `app/tools/` + `tests/` | Tools with tests | 6-7 |
| `app/prompts/`, `app/llm.py` | Prompts and model | 8 |
| `app/graph.py`, `app/state.py` | The agent graph | 9-11 |
| `app/api.py` | Channel / API | 12 |
| `app/ingest/` | Read-only Tally XML and Zoho Books importers | 13 |
| `EVALS.md`, `evals/` | Test conversations and pass rate | 14-15 |
| `app/tracing.py` | Langfuse tracing | 15 |
| `Dockerfile`, `docker-compose.yml` | Deploy | 16 |
| `ADOPTION.md`, `config/client.yaml` | Adoption kit | 17 |
| `app/client.py`, `config/client_beta.yaml`, `data/clients/` | Client profiles and the swap-test client | 17 |
| `PROGRESS.md` | What was built each day | 18 |

## Rules
| Rule | How it is kept |
|---|---|
| Never commit `.env`, API keys or real people's data. | `.env` is git-ignored and kept out of the Docker image; keys are read from the environment only; a test checks the code for key-like strings; traces mask tokens and keys. |
| Synthetic data only: never real company books. | Both clients' books are generated with a fixed seed ([DATA_CARD.md](DATA_CARD.md)); real books go outside the repo ([ADOPTION.md](ADOPTION.md)). |
| The LLM never calculates numbers. Python tools do all financial maths. | `compute_kpis` (exact decimals) does every calculation; figures in answers are written by code; every commentary draft is checked for numbers not in the tool results. |
| Read-only access to the books. | `run_sql` allows one `SELECT` on the four tables (SQLGlot), the database refuses writes, and importers never write back. "Delete…" and "UPDATE…" requests are refused. |
| Risky actions (messages, payments) wait for a human "yes". | Every report stops before `send_report_node` (`interrupt_before`); only the accountant's recorded approval of that exact PDF sends it. |
