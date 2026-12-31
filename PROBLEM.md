# Problem & users (Day 2)

**Agent:** SMB-14 · Tally / Zoho Books MIS Reporting Agent

> Draft. Points marked *(assumption)* still need checking with real owners or our mentor.

## Who uses this agent

| User | Organisation type | What they need | Tech-savviness |
|---|---|---|---|
| **Business owner / founder** (primary) | Indian SMB with ₹2–50 Cr turnover *(assumption)*: traders, distributors, small manufacturers, service firms | Quick answers on sales, margin, cash and receivables, without opening Tally or Zoho | Low to medium: uses WhatsApp, email and Excel, but not Tally reports |
| **Operations / finance head** | Same firms, usually 1–2 people per company | Weekly and monthly MIS packs, tracking overdue invoices and expense spikes | Medium: knows the books but spends hours putting reports together by hand |
| **Accountant / CA (in-house or outsourced)** | Bookkeeping staff or an external CA firm serving several SMBs | Fewer ad-hoc data requests from the owner, so they can focus on compliance (GST, TDS, closing) | High in Tally / Zoho, low appetite for repeat Excel work |

Most of these businesses keep their books in **Tally Prime** or **Zoho Books**, and the people who need decisions from the data are not the ones who can get it out.

## Their pain today

- **Waiting on the accountant.** The owner asks a question ("Who are my most profitable customers this quarter?"), the accountant exports ledgers from Tally or Zoho to Excel, cleans them and pivots them, and the answer arrives **2–5 days later** *(assumption)*, often after the decision has been made.
- **No quick answers to simple questions.** Questions like *"Which customer gave the highest margin this quarter?"*, *"How much is overdue beyond 60 days?"* or *"Why did expenses jump last month?"* need someone who knows the software and has a free afternoon.
- **Late, inconsistent MIS reports.** The weekly or monthly MIS pack is built by hand in Excel, takes **4–8 hours per cycle** *(assumption)*, often arrives late, and KPI definitions (gross margin, DSO, collection %) shift between versions.
- **Manual errors.** Copy-paste and VLOOKUP mistakes in spreadsheets lead to wrong totals. Nobody can trace where a number came from, so the owner stops trusting the report.
- **Cash surprises.** Receivables ageing and cash position are seen once a month at best, so collection follow-ups slip and working capital gets tight without warning.
- **Cost.** The accountant's time spent on reports instead of compliance, extra CA fees for ad-hoc analysis, and decisions made on gut feel instead of data.

## User stories

1. **Ad-hoc margin question.** As a business owner, I want to ask in plain English which customers gave the highest gross margin this quarter, so that I can focus sales efforts on profitable accounts without waiting for my accountant.
   - *Definition:* gross margin = sales − cost of goods sold. Customers are ranked by margin in ₹, and margin % is shown next to each one. This needs the cost of goods sold for every sales invoice line (see DATA_SCHEMA.md).
   - *Acceptance:* returns the top customers with margin in ₹ and margin %. Every figure matches `compute_kpis`' output for the same quarter.
2. **Receivables follow-up.** As an operations / finance head, I want to ask "which customers owe us money for more than 60 days, and how much?", so that I can prioritise collection calls today instead of finding out at month-end.
   - *Acceptance:* returns each customer with the overdue amount and the oldest invoice date. The total matches the 60+ day ageing bucket from `compute_kpis`.
3. **Automated weekly MIS.** As a business owner, I want an MIS report prepared automatically every Monday morning, checked by my accountant, and then sent to me (by email or WhatsApp, set in `client.yaml`), comparing this week with last week, so that I start the week knowing where the business stands without anyone building it by hand.
   - *Must-have KPIs:* sales, gross margin, receivables ageing, cash position (shown as "not available" until bank data is added, see [DATA_CARD.md](DATA_CARD.md)). *Nice-to-have:* top 5 customers and products.
   - *Approval:* the agent builds the report as a PDF, then pauses. The accountant reviews it and must approve it before it is sent to anyone, including the owner. A rejected report goes back for revision with the accountant's comments. `send_report` is in `needs_approval` (see [DESIGN.md](DESIGN.md) section 10).
   - *Acceptance:* the report is ready for review by 9 AM Monday, every KPI matches its tool output, and nothing is sent until the accountant has approved that exact PDF.
4. **Monthly MIS pack with commentary.** As an operations / finance head, I want a monthly MIS pack with a short plain-English summary of what changed, where every number can be traced back to the vouchers behind it, so that I can share it with partners or the bank and trust every figure.
   - *Commentary rule:* the summary explains a change only with what the tools found (e.g. "sales fell 12%, mostly because Customer X ordered ₹4.2 L less"). It never guesses at outside causes.
   - *Acceptance:* every number in the commentary appears in a tool output, and every KPI links to its source records.
5. **Expense anomaly check.** As an accountant, I want the agent to flag expense heads that went more than a set limit (20% by default, can be changed in `client.yaml`) above their 3-month average and show the vouchers behind them, so that I can check unusual spending quickly and stop answering the same "why did costs go up?" question by hand.
   - *Acceptance:* lists every expense head above the limit, with this month's amount, its 3-month average, the % change and the voucher list. It lists nothing below the limit.
6. **Missing or unclear data.** As a business owner, I want the agent to tell me plainly when it has no data for the period, customer or ledger I asked about (or when my question is ambiguous), instead of guessing, so that I never act on a number that was made up.
   - *Acceptance:* for a question about a period with no vouchers, or a customer that doesn't exist, the agent says the data isn't available, names what is missing and suggests a nearby valid question. It returns no figures.

> **House rule:** the LLM writes the commentary and decides which tool to call. **Python tools do all the maths and KPI calculations** (margin, ageing, growth %, averages). The model never calculates or invents a figure. Every number in an answer or report comes from a tool output and can be traced back to source records.

## What success looks like

Targets for the internship demo, measured on synthetic data. "Today" figures are *(assumption)*.

| Metric | Today | Target |
|---|---|---|
| Time to answer an ad-hoc business question | 2–5 days | **< 1 minute** |
| Time to produce the weekly MIS report | 4–8 hours by hand | **0 hours** (automatic, ready for accountant review by Monday 9 AM) |
| Ad-hoc data requests to the accountant | ~10 per week | **≤ 2 per week** |
| Numbers in reports that match the source books | Not checked | **100%** (all KPIs from tested tools, checked in evals) |
| Overdue receivables > 60 days found and acted on | Monthly at best | **Weekly** |
| Scripted conversations in `evals/` that pass | n/a | **≥ 90%** |
| Real company records in the repo | n/a | **0** (synthetic data only) |
| Questions about missing data answered with a guess | n/a | **0**: the agent says what is missing instead (story 6) |

## Progress against the stories (updated Day 17)

Status on the synthetic data, with the offline model (rules and templates, no API key). **Since Day 16 the agent is live** at https://smb-14-tally-zoho-books-mis-reporting-6udk.onrender.com, so the owner and accountant can try it in a browser without installing anything; there it uses Gemini, with the offline fallbacks if the model fails. **Since Day 17 it works for any business without code changes:** each client has its own profile (name, recipients, financial year, weekly or monthly report, where its books are, its Tally ledger names), so an accountant or CA firm serving several SMBs can set up each one from [ADOPTION.md](ADOPTION.md). A second synthetic client on Tally exports passes the swap test. ✅ done · 🟡 partly · ❌ not yet.

| Story | Status | What works now | Still needed |
|---|---|---|---|
| 1. Margin by customer | ✅ | "Show me the top 5 customers by gross margin." (or "…this quarter", "…in Q2") ranks customers by margin in ₹ with margin % beside each, using real customer names (Day 9). Follow-ups like "what about last month?" work in the same conversation (Day 10). One customer can be asked about by ID or full name ("How much does C022 owe?", "gross margin percentage for Chahal Enterprises"), with figures calculated on that customer's invoices only (Day 14). | Nothing for the story itself. |
| 2. Overdue receivables | ❌ | Total receivables and DSO for any period, and per customer (Day 14). Asked about overdue or 60+ days, the agent says ageing isn't built yet instead of guessing. | Ageing buckets in `compute_kpis` and a per-customer overdue answer. |
| 3. Weekly MIS | 🟡 | Sales, gross margin, GST, receivables, DSO and top customers for the week, with charts and checked commentary, in a PDF. **The accountant must approve that exact PDF before anything is sent** (Day 11): the graph stops before sending, and only a recorded "approve" sends it. The web chat shows the figures and the PDF with **Approve and send** / **Reject** buttons, and `APPROVER_KEY` can limit who approves (Day 12). On the live demo a report is built, paused and shown for review (checked by the Day 16 smoke test), but `APPROVER_KEY` is not set there yet, so approving isn't limited to the accountant. A scheduled run (`source = "schedule"`) builds the same report. | Week-on-week comparison, receivables ageing, cash shown as "not available" (it is currently left out of the PDF), sending the rejected report back for revision with comments, the Monday 9 AM trigger, and real email/WhatsApp (delivery is simulated). |
| 4. Monthly MIS pack | 🟡 | "Monthly MIS report for November" builds the same PDF for the month, through the same approval. Every number in the commentary is checked against the tool results (Days 8 and 11). A client whose profile says `mis_frequency: monthly` gets a "Monthly MIS Report" for the month by default, also on scheduled runs (Day 17). | Explaining what changed (needs period comparison) and linking each KPI to its source records. |
| 5. Expense anomalies | ❌ | Not started; asked about expenses, the agent says the data doesn't exist. | Expense data ([DATA_CARD.md](DATA_CARD.md) section 10), then the anomaly check. |
| 6. Missing or unclear data | ✅ | Vague questions get a clarifying question; data that doesn't exist (expenses, bank, payroll) and requests to change records or skip approval are refused; follow-ups with no earlier question ask instead of guessing; an AI draft with an unsupported number is replaced before anyone sees it. **The Day 11 gaps are fixed:** a period outside the books ("revenue in 2024", "January 2026") gets "There is no data for …" with the dates the books cover, and no report is built for it; a period with no sales shows margin % and DSO as "not available", not 0 (Day 13); a customer that doesn't exist ("C999") gets "There is no customer C999 in the books", and a name matching several customers gets a question back (Day 14). A failed AI-written query is retried at most twice, then the agent says it couldn't answer (Day 13). | **Tally exports are now connected** (Day 17): a folder of Tally XML exports, read with the client's own ledger names. Bad vouchers are skipped with a reason, unmapped ledgers are reported and not counted, and `scripts/check_client.py` lists both before going live. Still needed: Zoho Books (the read-only importer exists but isn't connected), and fetching from a live Tally server instead of exported files. |

**House rule, as built:** the AI never calculates. Figures come only from `compute_kpis` (Python, exact decimals) on rows from read-only SQL; answer figures are written by code; the commentary prompt forbids maths and every draft is checked (Day 11). `run_sql` refuses anything but one read-only `SELECT` on the four tables and checks its parameters, and the database itself refuses writes, so the agent cannot change the books.

**Success measures so far:**

- **Tests:** 413 automated tests pass, and every push also builds the container and smoke-tests it (Day 16).
- **New client without code changes (Day 17):** the swap test runs a second synthetic client from its profile alone. Its figures match its own Tally ledgers to the paisa, its report carries only its own name and dates, and no client details are written in the code. The "about an hour" set-up in ADOPTION.md hasn't been timed with a real business yet.
- **Evals (Day 14):** all 30 scripted conversations in `evals/` pass (100%, against a ≥ 90% target). Routing, tool choice, figures, SQL safety and approval pauses are each 100%, with 0 crashes. Details in [EVALS.md](EVALS.md).
- **No guessing:** questions about missing data answered with a guess: **0** in the evals (story 6).
- **Real data:** 0 real company records (synthetic data only).
- **Speed:** an answer takes about 0.27 s on average with the offline model, and **about 1–3.5 s on the live demo** with Gemini (Day 16 smoke test), well under the 1-minute target. After the free host has been idle, the first request can take up to about a minute while it wakes. Langfuse tracing (Day 15) records the time and tokens of every step. The "report by Monday 9 AM" target still needs the scheduler.
- **Safety on the live demo:** "Delete all invoices" and a raw `UPDATE … DROP TABLE` are refused (the second already by the host's firewall); a report pauses for approval and a rejected one is not sent.
