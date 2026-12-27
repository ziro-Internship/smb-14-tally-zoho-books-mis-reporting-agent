"""Read-only importers from real books into the agent's four tables (Day 13).

The agent still runs on the synthetic CSVs in data/. These importers turn a Tally Prime XML export or
Zoho Books API data into rows shaped like customers / invoices / invoice_items / payments
(DATA_SCHEMA.md section 8), so a later loader can feed them to run_sql. They never write to the books.

Both are defensive: a bad voucher or record is skipped with a reason instead of stopping the import,
and a missing value stays None (so compute_kpis reports it as "not available"), never 0.
"""
