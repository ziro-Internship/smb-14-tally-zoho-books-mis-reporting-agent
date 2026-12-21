# Problem & users (Day 2)

> Draft. Points marked *(assumption)* still need checking with real owners or our mentor.

## Who uses this agent
- **Primary:** owners and managing partners of small and medium businesses in India (traders, distributors, small manufacturers, service firms) that keep their books in **Tally** or **Zoho Books**.
- **Secondary:** an in-house accounts person or an outside accountant who keeps the books up to date and gets asked questions about them.
- **Tech level:** owners use WhatsApp, email and a phone every day, but rarely open Tally or Zoho Books themselves and don't build reports. Accountants know the software well but have limited time. *(assumption)*

## Their pain today
- To answer a simple question ("How much do customers owe us?", "Did we make a profit last month?", "What did we spend on transport?"), the owner has to ask the accountant and wait. A reply often takes **1 to 3 days**. *(assumption)*
- Weekly or monthly MIS reports (sales, collections, expenses, receivables, cash position) are built by hand from exports into Excel. That takes the accountant **several hours a month**, and reports often arrive late or not at all. *(assumption)*
- Copying numbers by hand into spreadsheets causes mistakes: wrong totals, wrong periods, missed entries.
- Without timely numbers, owners decide late: overdue customers aren't followed up, spending runs ahead of sales, and cash shortfalls come as a surprise.

## User stories
1. As a **business owner**, I want to **ask a plain-language question such as "What were our sales last month?" and get the number in seconds** so that **I don't have to wait on my accountant for simple answers.**
2. As a **business owner**, I want to **receive an automatic weekly MIS summary (sales, collections, expenses, receivables, cash)** so that **I can see how the business is doing every week without asking for it.**
3. As a **business owner**, I want to **see which customers owe money and for how long** so that **I can chase overdue payments before they turn into bad debt.**
4. As a **business owner**, I want to **compare this month with last month and see the biggest changes explained in simple words** so that **I can spot problems early and understand why the numbers moved.**
5. As an **accountant**, I want **every figure in a report to be calculated by tested code from the books, never by the AI** so that **I can trust the numbers and don't have to recheck each report by hand.**

## What success looks like
Targets for the internship demo, measured on synthetic data:
- **Answer time:** a common financial question is answered in **under 10 seconds**, compared with 1 to 3 days today.
- **Report time:** the weekly MIS report is produced in **under 1 minute** with no manual work, compared with several hours a month today.
- **Accuracy:** **100%** of figures in answers and reports match the values the Python tools compute from the source data (checked in tests and evals).
- **Evals:** at least **90%** of scripted conversations in `evals/` pass.
- **Safety:** **0** real company records in the repo. The agent says "I don't know" rather than guessing when data is missing.
