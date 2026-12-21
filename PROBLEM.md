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

## Progress against the stories (updated Day 6)

| Story | What exists now | Still needed |
|---|---|---|
| 1. Margin by customer | Synthetic data with cost prices (Day 4); `run_sql` reads revenue and cost per customer (Day 6) | `compute_kpis` for margin (Day 7), SQL Agent and answer (Days 8–11) |
| 2. Overdue receivables | Invoices, due dates and payments in the data; `run_sql` can fetch them | Ageing buckets in `compute_kpis` (Day 7), Q&A flow |
| 3. Weekly MIS | Data, design and approval gate in [DESIGN.md](DESIGN.md); `run_sql` for the report queries | `compute_kpis`, `make_chart`, `generate_mis_pdf`, `send_report`, scheduler and approval flow |
| 4. Monthly MIS pack | Same as story 3 | Same as story 3, with monthly periods |
| 5. Expense anomalies | Not started | Expense data does not exist yet ([DATA_CARD.md](DATA_CARD.md) section 10) |
| 6. Missing or unclear data | `run_sql` returns zero rows (never invented ones) for a period or customer with no data, and a safe error for a bad query | The agent turning that into a plain "no data" answer (Days 8–11) |

`run_sql` is read-only and tested (34 tests in `tests/test_sql_tool.py`), so the agent cannot change the books. It only fetches rows; every KPI above is still to be calculated by `compute_kpis`, in line with the house rule.
