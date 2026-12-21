# Data card (Day 4)

- **What:** a year (2025) of synthetic sales books for one fictional Indian SMB: customers, GST invoices, invoice lines with cost, and customer payments.
- **How made:** `scripts/generate_data.py` (Faker `en_IN`, seed 42). No LLM was used to generate data.
- **Rows:** customers 50 · invoices 200 · invoice_items 417 · payments 208 (with `--rows 200`).
- **Real data?** No. Every name, number and record is fake.
- **Known gaps:** no expenses, bank balances, credit notes, discounts or advance payments (see section 10).
- **How the agent reads it (Day 6):** through the read-only `run_sql` tool, which loads the CSVs into an in-memory SQLite database (see section 11). The data itself did not change on Day 6 or Day 7.
- **KPIs (Day 7):** calculated from this data by `compute_kpis` ([app/tools/kpi_tool.py](app/tools/kpi_tool.py)), which reproduces the section 5 figures exactly (see section 12).

> **All records are artificially generated synthetic data.** They contain no real customer records, no real PANs or GSTINs, and no real accounting transactions. Any resemblance of a generated name to a real business or person is coincidental.

## 1. Dataset overview

| | |
|---|---|
| Files | `data/customers.csv`, `data/invoices.csv`, `data/invoice_items.csv`, `data/payments.csv` |
| Schema | [DATA_SCHEMA.md](DATA_SCHEMA.md) (field names and types match it exactly) |
| Period | Invoices 2025-01-15 to 2025-12-20; payments up to 2025-12-31 |
| Currency | INR, 2 decimal places (rupees and paise) |
| Format | UTF-8 CSV with a header row; dates as `YYYY-MM-DD`; money as plain numbers such as `47200.00` |
| Seller | One fictional business registered in **Telangana** (GST state code 36) |
| Size | About 80 KB in total |

`data/sample.json` is the template's older demo file. It is still used by `app/tools/example_tool.py` and its tests, so it was left unchanged. It is not part of this dataset.

## 2. Dataset purpose

This data lets us build and test the MIS agent without touching anyone's real books. It is designed to exercise the user stories in [PROBLEM.md](PROBLEM.md):

- **Story 1 (margin by customer):** every invoice line has a cost price, and margins differ by item and customer.
- **Story 2 (overdue receivables):** about a third of invoices are unpaid or part-paid, with due dates spread across the year.
- **Stories 3 and 4 (weekly and monthly MIS):** a full year of dated invoices and payments to compare period on period.
- **Story 6 (missing data):** gaps are known and controlled, e.g. no invoices before 2025-01-15 and individual customers without a GSTIN.

It is also the fixed input for the Day 6–7 tool tests and the Day 14–15 evals. Because the seed is fixed, the same numbers come out every time.

## 3. Faker locale and generation method

- **Locale:** `Faker("en_IN")` for Indian business names (`fake.company()`) and person names (`fake.name()`).
- **Seed:** `--seed 42` (default) seeds both Faker and Python's `random`. Same seed and row count give byte-identical CSVs.
- **Size:** `--rows N` sets the number of invoices. The script then makes `max(3, N // 4)` customers, 1–4 lines per invoice, and 0–4 payments per invoice (a failed payment and its retry count separately).
- **Money:** all amounts use Python `Decimal`, rounded half-up to 2 places. No floats are stored.
- **Generation steps:**
  1. **Customers:** type (Retailer 40%, Distributor 25%, Corporate 20%, Individual 15%), city weighted towards Telangana, GSTIN-like ID for businesses, `created_at` in Jan–Jun 2025.
  2. **Invoices:** a customer is picked (a few accounts buy much more often), then an invoice date after the customer was created. Invoices are numbered in date order.
  3. **Lines:** one GST rate per invoice (5%, 12%, 18% or 28%), 1–4 items from a 16-item catalogue at that rate, with quantity, unit price and a cost price 8–65% below selling price depending on the item.
  4. **GST:** CGST + SGST for Telangana customers, IGST for everyone else (section 7).
  5. **Payments:** each invoice gets one scenario: paid in full (45%), paid in two parts (15%), part-paid (20%) or unpaid (20%). 2% become Draft and 3% Cancelled, with no payments. Some cheques or UPI transfers fail and are paid again by NEFT, and some cheques are still Pending at year end.
  6. **Status:** each invoice's `status` is set from its completed payments, so the two always agree.
- **Validation:** after writing, the script reads the CSVs back and checks every rule in section 9. It exits with an error if any rule fails.

## 4. Table names and descriptions

| Table | File | One row is | Rows |
|---|---|---|---|
| `customers` | `customers.csv` | A customer we sell to (a Sundry Debtors ledger in Tally, a contact in Zoho Books) | 50 |
| `invoices` | `invoices.csv` | A GST sales invoice, with subtotal, tax split and total | 200 |
| `invoice_items` | `invoice_items.csv` | One line on an invoice, with selling price and cost price | 417 |
| `payments` | `payments.csv` | A payment against one invoice, including failed and pending ones | 208 |

## 5. Row counts

With `python scripts/generate_data.py --rows 200` (seed 42):

| Breakdown | Counts |
|---|---|
| Customers by type | Retailer 20 · Distributor 12 · Corporate 9 · Individual 9 |
| Customers by state | Telangana 26 · Andhra Pradesh 7 · Maharashtra 6 · Rajasthan 4 · Tamil Nadu 3 · Karnataka 2 · Kerala 2 |
| Invoices by status | Paid 121 · Partially Paid 35 · Unpaid 36 · Draft 6 · Cancelled 2 |
| Invoices by GST type | Intra-state (CGST + SGST) 64 · Inter-state (IGST) 136 |
| Invoices by GST rate | 18% 80 · 5% 52 · 12% 46 · 28% 22 |
| Lines per invoice | 1 to 4 |
| Payments by status | Completed 187 · Failed 10 · Pending 11 |
| Payments by mode | NEFT 72 · UPI 61 · Cheque 49 · Cash 13 · Card 7 · RTGS 6 |

Headline figures (Draft and Cancelled invoices excluded), as printed by the script:

| KPI | Value |
|---|---|
| Total revenue | ₹1,92,23,123.00 |
| Total cost | ₹1,47,17,974.20 |
| Gross profit | ₹45,05,148.80 |
| Gross margin | 23.44% |
| Total GST | ₹26,61,223.06 |
| Billed including GST | ₹2,18,84,346.06 |
| Received (Completed payments) | ₹1,61,29,384.97 |
| Outstanding | ₹57,54,961.09 |

Since Day 7 these are the expected answers in `tests/test_tools.py`: `compute_kpis` on the full year 2025 returns exactly these values (receivables as of 2025-12-31 equal the outstanding figure). If the seed or row count changes, they change too, and that test must be updated.

## 6. Important fields

| Field | What it is | How it is made |
|---|---|---|
| `customers.gstin` | GSTIN-like test ID, 15 characters | GST state code + placeholder PAN `AAAAA` + 4-digit number + letter + `1Z` + a **deliberately wrong** check character. Real GSTINs pass a checksum; these never do, so none can be a real registration. Empty for Individual (B2C) customers. |
| `customers.state` | Customer's state | Decides CGST + SGST (Telangana) vs IGST (any other state) |
| `customers.email` | Contact email | Always on the reserved `example.com` domain |
| `customers.phone` | Contact phone | Fictional range `+91900000xxxx`, numbered by customer |
| `invoices.status` | Payment status as recorded in the books | Calculated from completed payments; "overdue" is **not** stored |
| `invoice_items.item_id` | ID of the **invoice line** (`IT0001`…) | Not a product ID; the same product on two invoices has two IDs |
| `invoice_items.cost_price` | Our cost per unit | Needed for gross margin |
| `payments.payment_status` | `Completed`, `Pending` or `Failed` | Only `Completed` counts as money received |
| `payments.account_type` | Where the money went: `Bank` or `Cash` | `Cash` only for cash payments |

**Ledger names.** The CSVs have no ledger column. When this data is mapped to Tally (DATA_SCHEMA.md section 8), each table lines up with these standard ledgers and groups:

| Our data | Tally ledger / group |
|---|---|
| Each customer | A ledger under **Sundry Debtors** |
| `subtotal` | **Sales Accounts** (sales ledger) |
| `cgst_amount`, `sgst_amount`, `igst_amount` | **Output CGST**, **Output SGST**, **Output IGST** under Duties & Taxes |
| Payments with `account_type = Bank` | A **Bank Accounts** ledger |
| Payments with `account_type = Cash` | **Cash-in-Hand** |

## 7. Financial calculations

The generator calculates these when building each row, and the validator checks them again on the saved CSVs. Since Day 7, `compute_kpis` in `app/tools/kpi_tool.py` uses the same formulas on this data. The LLM never calculates; it only explains the tools' results.

| Calculation | Formula | Stored in |
|---|---|---|
| Line revenue | `quantity × unit_price` | `invoice_items.revenue` |
| Line cost | `quantity × cost_price` | `invoice_items.cost_amount` |
| Invoice subtotal | Σ line `revenue` | `invoices.subtotal` |
| Intra-state GST (Telangana customer) | `cgst = sgst = subtotal × gst_rate ÷ 200`, `igst = 0` | `invoices.cgst_amount`, `sgst_amount` |
| Inter-state GST (other states) | `igst = subtotal × gst_rate ÷ 100`, `cgst = sgst = 0` | `invoices.igst_amount` |
| GST | CGST + SGST + IGST | Calculated, not stored |
| Invoice total | Subtotal + GST | `invoices.total_amount` |
| Gross profit | Revenue − Cost | Calculated by tools |
| Gross margin % | Gross profit ÷ Revenue × 100 | Calculated by tools; "not available" when revenue is 0 |
| Outstanding | Invoice total − Σ `Completed` payments | Calculated by tools |
| DSO | Receivables ÷ invoice totals in the period × days in the period | Calculated by `compute_kpis` (Day 7) |
| GST payable | Output GST − input tax credit | **Not available** from this data: there is no purchase GST (see section 10) |

Every amount is rounded half-up to the paisa at each step shown above, so totals match exactly with no rounding differences.

## 8. Relationships between tables

```
customers 1 ──< invoices 1 ──< invoice_items
                    │
                    1
                    └──< payments
```

- `invoices.customer_id` → `customers.customer_id`: a customer has many invoices.
- `invoice_items.invoice_id` → `invoices.invoice_id`: an invoice has 1–4 lines.
- `payments.invoice_id` → `invoices.invoice_id`: an invoice has 0–4 payments (at most 3 in the committed dataset).

Every foreign key points to an existing row, every invoice has at least one line, and no customer is invoiced before their `created_at` date.

## 9. Validation rules

The script checks these after every run, and `python scripts/generate_data.py --validate-only` re-checks the current CSVs. Results for the committed dataset: **all 11 checks pass.**

| Check | What it verifies |
|---|---|
| Duplicate IDs | All four primary keys are unique and not empty |
| Missing values | Every field is filled, except `gstin` for Individual customers |
| Foreign keys | Every customer and invoice reference exists; every invoice has lines |
| Negative amounts | No negative money values; quantities and payment amounts above 0 |
| Line revenue and cost | `revenue` and `cost_amount` equal quantity × price, to the paisa |
| GST calculations | Correct CGST/SGST or IGST split for the customer's state; lines share the invoice's rate |
| Invoice totals | Subtotal = Σ line revenue; total = subtotal + CGST + SGST + IGST |
| Dates | Due date ≥ invoice date; payment ≥ invoice date; invoice ≥ customer created date; all within 2025 |
| Payment consistency | Completed payments never exceed the invoice total; status matches payments; no payments on Draft or Cancelled invoices; Cash mode ⇔ Cash account |
| GSTIN format and allowed values | GSTIN is 15 characters and starts with the customer's state code; status, mode and type fields use only the allowed values |
| Synthetic-only guards | GSTINs use the `AAAAA` placeholder with an invalid check character; emails on `example.com`; phones in the fictional range |

The checks were also tested by deliberately corrupting copies of the data: a duplicate ID, a missing email, a broken foreign key, a negative price, a 1-paisa revenue error, a wrong CGST, a wrong total, a wrong status, an overpayment, a due date before the invoice date and a GSTIN with a valid check character. Every one was caught.

## 10. Data limitations

- **Sales side only.** There are no expenses, purchases, bank balances or cash position, so story 5 (expense anomalies) and the cash KPI in story 3 can't be tested on this data yet.
- **No input tax credit.** Without purchase GST, `compute_kpis` can report output GST (GST payable *before* input tax credit) but not net GST payable, which it marks "not available" unless an input tax credit amount is given.
- **Every sale is treated as a credit sale.** DSO uses all invoice totals (including GST), because the data has no cash-sale flag.
- **One GST rate per invoice.** Real invoices often mix rates. The generator keeps one rate per invoice so `invoices.gst_rate` stays meaningful. Mixed-rate handling (DATA_SCHEMA.md rule 9) is not exercised.
- **GST rates are illustrative,** not the legally correct rate for each item.
- **No discounts, credit notes, returns, round-off lines, TDS, or advance payments** not linked to an invoice.
- **Whole-number quantities only,** following the schema's `INTEGER` type.
- **No product list.** `item_id` identifies a line; "top products" must group by `item_name`.
- **Simplified patterns.** Payment behaviour, seasonality and customer mix are random draws, not modelled on real businesses. Don't read business insight into the trends.
- **Names come from Faker.** They are made up, but a generated company name may by chance match a real business. GSTINs, emails and phones are guaranteed fictional; names are not checked against real registries.
- **Status is as of 2025-12-31.** Pending cheques stay pending, and "overdue" depends on the report date the tools are given.

## 11. How the agent reads this data (Day 6)

The agent never opens the CSVs directly. The `run_sql` tool in [app/tools/sql_tool.py](app/tools/sql_tool.py) loads the four files into an **in-memory SQLite database** on its first call, and every question is answered with a read-only SQL query against it.

- **The CSV files are only read, never written.** The database is a copy in memory, locked against writes (`PRAGMA query_only` plus a SQLite authorizer). Only one SELECT on `customers`, `invoices`, `invoice_items` and `payments` is allowed (checked with SQLGlot). A test confirms the CSVs are byte-for-byte unchanged after queries, including refused write attempts.
- **Table and column names** are exactly those in section 4 and [DATA_SCHEMA.md](DATA_SCHEMA.md).

What changes when the data is inside SQLite:

| In the CSV | In SQL queries | Why it matters |
|---|---|---|
| Empty `gstin` (Individual customers) | `NULL` | Use `WHERE gstin IS NULL`, not `= ''`. 9 customers have no GSTIN. |
| Money such as `47200.00` and `1976.24` | Numbers: whole rupees become integers (`47200`), others decimals (`1976.24`) | A single value reads back exactly as written. A SQL `SUM` over decimals uses floating point and can be off by tiny fractions, so `compute_kpis` (Day 7) redoes the maths with `Decimal` before any number is shown. |
| Dates such as `2025-04-05` | Text in `YYYY-MM-DD` form | Comparisons and `BETWEEN` work, because ISO dates sort correctly as text. |
| `quantity` | Integer | |

**If you regenerate the data,** restart the app or test run. `run_sql` loads the CSVs once per process, so it won't see new files until then.

## 12. KPIs calculated from this data (Day 7)

`compute_kpis` reads the rows through `run_sql` and calculates with `Decimal`, following section 7. On the full year 2025 it returns:

| KPI | Value | Matches |
|---|---|---|
| Revenue (before GST) | ₹1,92,23,123.00 | Section 5 |
| COGS | ₹1,47,17,974.20 | Section 5 |
| Gross margin | ₹45,05,148.80 (23.44%) | Section 5 |
| Output GST | ₹26,61,223.06 (CGST ₹3,97,681.94 · SGST ₹3,97,681.94 · IGST ₹18,65,859.18) | Section 5 total |
| Receivables at 2025-12-31 | ₹57,54,961.09 | Section 5 "Outstanding" |
| DSO | 95.98 days | New on Day 7 |
| GST payable (after input tax credit) | Not available | No purchase GST in the data |

The first five rows are checked by a test on every run, so a change to the generator or the KPI code that moves any of them by even one paisa fails the test suite.

How the data's quirks are handled:

- **Draft (6) and Cancelled (2) invoices** are left out of every KPI, which is why the year has 192 invoices in the KPIs, not 200.
- **Failed and Pending payments** don't count as received. Only Completed payments reduce receivables.
- **Receivables include older unpaid invoices,** not just those dated in the period asked about.
- **A missing value** (none exist in this dataset) would make the affected KPI "not available" instead of being counted as 0.

The charts and the weekly MIS PDF are drawn from these same figures. They are written to `outputs/`, which is not part of the dataset and is ignored by git.
