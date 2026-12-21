# Data

Only **synthetic** (fake) data goes here, made by `scripts/generate_data.py`. Never commit real names, phone numbers or customer records.

Described in [DATA_CARD.md](../DATA_CARD.md) (Day 4). Table and column definitions are in [DATA_SCHEMA.md](../DATA_SCHEMA.md) (Day 3).

## Files

| File | Rows | What it holds |
|---|---|---|
| `customers.csv` | 50 | Customers, with state and a fictional GSTIN-like ID |
| `invoices.csv` | 200 | GST sales invoices: subtotal, CGST / SGST / IGST, total, status |
| `invoice_items.csv` | 417 | Invoice lines, with selling price and cost price |
| `payments.csv` | 208 | Payments against invoices, including failed and pending ones |
| `sample.json` | 50 | The template's older demo file. Still used by `app/tools/example_tool.py` and its tests; not part of the accounting dataset. |

## Make or check the data

```bash
python scripts/generate_data.py --rows 200        # regenerate the four CSVs (seed 42, same output every time)
python scripts/generate_data.py --validate-only   # re-check the CSVs against the DATA_SCHEMA.md rules
```

## How the agent reads it (Day 6)

The agent never edits these files. The `run_sql` tool ([app/tools/sql_tool.py](../app/tools/sql_tool.py)) loads the four CSVs into a read-only, in-memory SQLite database and answers questions with a single SELECT query.

- **The files are only read, never written.** Tests check that they are byte-for-byte unchanged after queries.
- **An empty `gstin` becomes `NULL`** in SQL. Use `gstin IS NULL`.
- **`run_sql` loads the files once per process.** After regenerating them, restart the app or test run.

More detail in [DATA_CARD.md](../DATA_CARD.md) section 11.
