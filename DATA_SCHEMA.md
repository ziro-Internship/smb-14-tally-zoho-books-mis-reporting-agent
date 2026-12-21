# Data schema (Day 3)

> **All data is synthetic.** Every company, person, GSTIN, phone number and email below is made up. No real business or customer data is used anywhere in this project.

## 1. Project Overview

The **SMB-14 Tally / Zoho Books MIS Reporting Agent** answers a small business owner's questions about their books in plain English and sends MIS reports automatically (see [PROBLEM.md](PROBLEM.md)).

This file defines the data the agent works on: four core tables that cover **who we sell to, what we billed, what it cost us, and what has been paid**. That is enough to answer user stories 1–4 and 6 (margin by customer, overdue receivables, weekly and monthly MIS, missing-data handling).

**House rule:** Python tools in `app/tools/` do **all** the calculations on these tables. The LLM only chooses which tool to call and writes the commentary around the numbers the tools return. It never adds, multiplies or estimates a figure itself.

## 2. Database Design

- **Four tables:** `customers`, `invoices`, `invoice_items`, `payments`.
- **Seller (our business):** a single fictional business registered in **Telangana** (state code 36). This decides whether an invoice carries CGST + SGST (customer in the same state) or IGST (customer in another state). *(assumption)*
- **Money:** all amounts are in **INR**, stored as `DECIMAL(12,2)` (rupees and paise). Python tools use `decimal.Decimal`, never `float`, and round to 2 places with round-half-up.
- **GST rates:** stored as a percentage, e.g. `18.00` means 18%. Rates in the sample data are illustrative only, not tax advice.
- **Dates:** ISO format `YYYY-MM-DD`. Sample data uses dates in **2025**.
- **IDs:** readable text keys with a prefix: `C001` (customer), `INV-2025-0001` (invoice), `IT001` (invoice line), `PAY-2025-0001` (payment).
- **Stored vs calculated:** an invoice's `status` is stored as entered in the books. "Overdue" is **not** stored: tools calculate it from `due_date`, the outstanding amount and the report date.

## 3. Table Definitions

### Table 1: `customers`

One row per customer (a "sundry debtor" ledger in Tally, a "contact" in Zoho Books).

| Field | Type | Key | Required | Notes |
|---|---|---|---|---|
| customer_id | VARCHAR(10) | **PK** | Yes | e.g. `C001` |
| customer_name | VARCHAR(150) | | Yes | Fictional business name |
| email | VARCHAR(150) | | No | Uses the reserved `example.com` domain |
| phone | VARCHAR(15) | | No | `+91` followed by 10 digits; fictional |
| city | VARCHAR(80) | | Yes | |
| state | VARCHAR(50) | | Yes | Decides CGST/SGST vs IGST |
| gstin | VARCHAR(15) | | No | 15 characters; empty for unregistered (B2C) customers |
| customer_type | VARCHAR(20) | | Yes | One of `Distributor`, `Retailer`, `Corporate`, `Individual` |
| created_at | DATE | | Yes | Date the customer was added to the books |

### Table 2: `invoices`

One row per sales invoice (a sales voucher in Tally).

| Field | Type | Key | Required | Notes |
|---|---|---|---|---|
| invoice_id | VARCHAR(20) | **PK** | Yes | e.g. `INV-2025-0001` |
| customer_id | VARCHAR(10) | **FK** → `customers.customer_id` | Yes | |
| invoice_date | DATE | | Yes | |
| due_date | DATE | | Yes | On or after `invoice_date` |
| subtotal | DECIMAL(12,2) | | Yes | Before GST; equals the sum of its lines' `revenue` |
| gst_rate | DECIMAL(5,2) | | Yes | Invoice-level rate; see the note on mixed rates in section 7 |
| cgst_amount | DECIMAL(12,2) | | Yes | 0 for inter-state invoices |
| sgst_amount | DECIMAL(12,2) | | Yes | 0 for inter-state invoices |
| igst_amount | DECIMAL(12,2) | | Yes | 0 for intra-state invoices |
| total_amount | DECIMAL(12,2) | | Yes | `subtotal + cgst + sgst + igst` |
| status | VARCHAR(20) | | Yes | One of `Draft`, `Unpaid`, `Partially Paid`, `Paid`, `Cancelled` |

### Table 3: `invoice_items`

One row per line on an invoice.

| Field | Type | Key | Required | Notes |
|---|---|---|---|---|
| item_id | VARCHAR(10) | **PK** | Yes | Identifies the **invoice line**, e.g. `IT001` |
| invoice_id | VARCHAR(20) | **FK** → `invoices.invoice_id` | Yes | |
| item_name | VARCHAR(150) | | Yes | Product or service sold |
| quantity | INTEGER | | Yes | Greater than 0 |
| unit_price | DECIMAL(12,2) | | Yes | Selling price per unit, before GST |
| cost_price | DECIMAL(12,2) | | Yes | Our cost per unit (needed for gross margin) |
| revenue | DECIMAL(12,2) | | Yes | `quantity × unit_price` |
| cost_amount | DECIMAL(12,2) | | Yes | `quantity × cost_price` |
| gst_rate | DECIMAL(5,2) | | Yes | GST rate for this line |

### Table 4: `payments`

One row per payment received against an invoice (a receipt voucher in Tally, a "customer payment" in Zoho Books).

| Field | Type | Key | Required | Notes |
|---|---|---|---|---|
| payment_id | VARCHAR(20) | **PK** | Yes | e.g. `PAY-2025-0001` |
| invoice_id | VARCHAR(20) | **FK** → `invoices.invoice_id` | Yes | |
| payment_date | DATE | | Yes | On or after the invoice date |
| payment_amount | DECIMAL(12,2) | | Yes | Greater than 0 |
| payment_mode | VARCHAR(20) | | Yes | One of `UPI`, `NEFT`, `RTGS`, `Cheque`, `Cash`, `Card` |
| account_type | VARCHAR(20) | | Yes | Account the money went into: `Bank` or `Cash` *(assumption)* |
| payment_status | VARCHAR(20) | | Yes | One of `Completed`, `Pending`, `Failed`. Only `Completed` counts as received. |

## 4. Sample Synthetic Data

Three linked records per table. Customers `C001` and `C002` are in Telangana (CGST + SGST). `C003` is in Karnataka (IGST). The GSTIN-like IDs follow the 15-character layout, but their check digit is deliberately not valid, so they cannot belong to a real business.

### customers

| customer_id | customer_name | email | phone | city | state | gstin | customer_type | created_at |
|---|---|---|---|---|---|---|---|---|
| C001 | Deccan Spice Traders Pvt Ltd | accounts@deccanspice.example.com | +919000000001 | Hyderabad | Telangana | 36AAAAA0001A1Z1 | Distributor | 2025-01-10 |
| C002 | Lakeview Home Stores | billing@lakeviewhome.example.com | +919000000002 | Warangal | Telangana | 36AAAAA0002B1Z2 | Retailer | 2025-02-05 |
| C003 | Nandi Hills Hospitality LLP | finance@nandihills.example.com | +919000000003 | Bengaluru | Karnataka | 29AAAAA0003C1Z3 | Corporate | 2025-03-12 |

### invoices

| invoice_id | customer_id | invoice_date | due_date | subtotal | gst_rate | cgst_amount | sgst_amount | igst_amount | total_amount | status |
|---|---|---|---|---|---|---|---|---|---|---|
| INV-2025-0001 | C001 | 2025-04-05 | 2025-05-05 | 40,000.00 | 18.00 | 3,600.00 | 3,600.00 | 0.00 | 47,200.00 | Paid |
| INV-2025-0002 | C002 | 2025-05-12 | 2025-06-11 | 48,000.00 | 12.00 | 2,880.00 | 2,880.00 | 0.00 | 53,760.00 | Partially Paid |
| INV-2025-0003 | C003 | 2025-06-20 | 2025-07-20 | 60,000.00 | 5.00 | 0.00 | 0.00 | 3,000.00 | 63,000.00 | Unpaid |

### invoice_items

| item_id | invoice_id | item_name | quantity | unit_price | cost_price | revenue | cost_amount | gst_rate |
|---|---|---|---|---|---|---|---|---|
| IT001 | INV-2025-0001 | Stainless steel storage container (10 L) | 50 | 800.00 | 560.00 | 40,000.00 | 28,000.00 | 18.00 |
| IT002 | INV-2025-0002 | Cotton bed linen set | 40 | 1,200.00 | 850.00 | 48,000.00 | 34,000.00 | 12.00 |
| IT003 | INV-2025-0003 | Basmati rice, 25 kg bag | 30 | 2,000.00 | 1,650.00 | 60,000.00 | 49,500.00 | 5.00 |

### payments

| payment_id | invoice_id | payment_date | payment_amount | payment_mode | account_type | payment_status |
|---|---|---|---|---|---|---|
| PAY-2025-0001 | INV-2025-0001 | 2025-04-28 | 47,200.00 | NEFT | Bank | Completed |
| PAY-2025-0002 | INV-2025-0002 | 2025-06-05 | 30,000.00 | UPI | Bank | Completed |
| PAY-2025-0003 | INV-2025-0003 | 2025-07-15 | 63,000.00 | Cheque | Bank | Failed |

**How the sample hangs together:**

- **INV-2025-0001** was paid in full by NEFT, so its status is `Paid` and nothing is outstanding.
- **INV-2025-0002** received ₹30,000 of ₹53,760, so it is `Partially Paid` with ₹23,760 outstanding.
- **INV-2025-0003**'s cheque **bounced** (`Failed`), so it does not count as received. The invoice stays `Unpaid` with ₹63,000 outstanding. This row exists to test the rule that only `Completed` payments reduce what is owed.

## 5. Table Relationships

```
customers 1 ──< invoices 1 ──< invoice_items
                    │
                    1
                    └──< payments
```

| Relationship | Type | Join | Meaning |
|---|---|---|---|
| customers → invoices | one-to-many | `invoices.customer_id = customers.customer_id` | A customer can have many invoices; each invoice belongs to exactly one customer. |
| invoices → invoice_items | one-to-many | `invoice_items.invoice_id = invoices.invoice_id` | An invoice has one or more lines; each line belongs to exactly one invoice. |
| invoices → payments | one-to-many | `payments.invoice_id = invoices.invoice_id` | An invoice can be paid in several parts, or not at all. |

Customer-level figures, like margin by customer (story 1) or overdue amount by customer (story 2), go through `invoices` to reach `invoice_items` or `payments`. There is no direct link from `customers` to items or payments.

## 6. Financial KPI Calculations

**Python tools calculate every KPI. The LLM never does.** The LLM decides which tool to call (for example "margin by customer for Q1 FY 2025-26"), receives the tool's result, and explains it in plain English: what changed, which customer or item drove it, and what to look at next. Every number in its answer must come from a tool result.

All KPIs below exclude `Draft` and `Cancelled` invoices and filter by `invoice_date` within the period asked for, unless stated otherwise.

| KPI | Formula | Calculated from |
|---|---|---|
| **Total Revenue** | Σ `invoice_items.revenue` | Item lines of invoices in the period |
| **Total Cost** | Σ `invoice_items.cost_amount` | Same item lines |
| **Gross Profit** | Total Revenue − Total Cost | The two figures above |
| **Gross Margin %** | (Gross Profit ÷ Total Revenue) × 100 | Shown as "not available" if Total Revenue is 0, never as a division error or 0% |
| **Total GST** | Σ (`cgst_amount` + `sgst_amount` + `igst_amount`) | Invoices in the period |
| **Outstanding Amount** | `invoices.total_amount` − Σ `payments.payment_amount` where `payment_status = 'Completed'` | Per invoice, then added up per customer or for the whole business |

**Worked example on the sample data:**

| KPI | Calculation | Result |
|---|---|---|
| Total Revenue | 40,000 + 48,000 + 60,000 | **₹1,48,000.00** |
| Total Cost | 28,000 + 34,000 + 49,500 | **₹1,11,500.00** |
| Gross Profit | 1,48,000 − 1,11,500 | **₹36,500.00** |
| Gross Margin % | 36,500 ÷ 1,48,000 × 100 | **24.66%** |
| Total GST | (3,600 + 3,600) + (2,880 + 2,880) + 3,000 | **₹15,960.00** |
| Outstanding Amount | 1,63,960 invoiced − 77,200 received | **₹86,760.00** (INV-0002 ₹23,760 + INV-0003 ₹63,000) |

**Margin by customer** (story 1), from the same data:

| Customer | Revenue | Gross Profit | Gross Margin % |
|---|---|---|---|
| C002 Lakeview Home Stores | ₹48,000 | **₹14,000** | 29.17% |
| C001 Deccan Spice Traders | ₹40,000 | ₹12,000 | **30.00%** |
| C003 Nandi Hills Hospitality | ₹60,000 | ₹10,500 | 17.50% |

Ranked by margin in ₹ (as PROBLEM.md story 1 defines it), C002 comes first. Ranked by margin %, C001 does. The tool must make clear which ranking it used.

**Overdue / ageing** (story 2) uses the same outstanding amount, grouped by days past `due_date` on the report date (buckets 0–30, 31–60, 61–90, 90+). On 2025-09-30, INV-2025-0002 is 111 days overdue (90+) and INV-2025-0003 is 72 days overdue (61–90).

## 7. Data Validation Rules

Tools check these rules when data is loaded. A row that breaks a rule is reported, not silently fixed or dropped.

**Keys and links**
1. Every primary key is unique and not empty.
2. Every `invoices.customer_id` exists in `customers`. Every `invoice_items.invoice_id` and `payments.invoice_id` exists in `invoices`.
3. Every invoice has at least one line in `invoice_items`.

**Line amounts**
4. `quantity` > 0, and `unit_price` and `cost_price` ≥ 0.
5. `revenue = quantity × unit_price` and `cost_amount = quantity × cost_price`, to the paisa.

**Invoice amounts and GST**
6. `subtotal` = Σ `revenue` of the invoice's lines.
7. GST type follows the customer's state. Same state as the seller (Telangana): `cgst_amount = sgst_amount = subtotal × gst_rate ÷ 200` and `igst_amount = 0`. Different state: `igst_amount = subtotal × gst_rate ÷ 100` and CGST = SGST = 0.
8. `total_amount = subtotal + cgst_amount + sgst_amount + igst_amount`.
9. **Mixed GST rates:** if an invoice's lines carry different `gst_rate` values, the invoice-level `gst_rate` cannot describe it. GST is then checked line by line (Σ line revenue × line rate), and the invoice-level `gst_rate` is ignored. In the sample data each invoice has a single rate.
10. A small rounding difference (up to ₹1 per invoice) is allowed but reported, because Tally and Zoho Books round GST per line.

**Dates**
11. `due_date` ≥ `invoice_date`, and `payment_date` ≥ the invoice's `invoice_date`.

**Payments and status**
12. `payment_amount` > 0. Σ `Completed` payments on an invoice must not exceed `total_amount`; an overpayment is flagged.
13. Stored `status` must match the payments: `Paid` ⇔ outstanding = 0; `Partially Paid` ⇔ 0 < outstanding < total; `Unpaid` ⇔ no completed payments.
14. Payments must not be recorded against `Draft` or `Cancelled` invoices.

**Customers**
15. `gstin`, when present, is 15 characters and its first two digits match the customer's state code (e.g. `36` Telangana, `29` Karnataka).
16. Fields like `customer_type`, `status`, `payment_mode`, `account_type` and `payment_status` only take the values listed in section 3.

**Synthetic data only**
17. Emails use `example.com`, phones use the fictional `+9190000000xx` range, and GSTIN-like IDs use the `AAAAA` placeholder PAN with an invalid check digit.

## 8. Future Integration with Tally and Zoho Books

During the internship the agent reads **synthetic data only** (generated on Day 4 by `scripts/generate_data.py`). Later, the same four tables can be filled from a real client's books by a read-only import step. The tools and their calculations stay the same; only the loader changes.

| Our table | Tally Prime | Zoho Books (API v3) |
|---|---|---|
| customers | Ledgers under the *Sundry Debtors* group | `contacts` (customer type) |
| invoices | Sales vouchers, with GST from the CGST, SGST and IGST ledgers | `invoices` |
| invoice_items | Inventory entries on sales vouchers; cost from stock item cost | Invoice `line_items`; cost from item purchase rate |
| payments | Receipt vouchers, matched by bill-wise reference | `customerpayments`, with the invoices each payment applies to |

**Ground rules for a real integration:**

- **Read-only access.** The agent never creates or edits vouchers, invoices or payments in the client's books.
- **Credentials stay out of the repo.** Zoho OAuth client IDs, secrets and refresh tokens, and the Tally host and port, go in `.env` (never committed). Only `.env.example` with empty placeholders goes in git.
- **Tally** exposes data over its local XML-over-HTTP interface (port 9000 by default), so the import has to run on a machine that can reach the Tally server.
- **Zoho Books** needs an organisation ID plus an OAuth token with read-only scopes, and must respect its API rate limits.
- **Gaps to close first:** these four tables don't yet cover expenses and bank balances (needed for story 5 and the cash position KPI in story 3), credit notes and returns, or advance payments not tied to an invoice.
