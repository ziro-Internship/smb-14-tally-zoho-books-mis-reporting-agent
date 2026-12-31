# Adoption kit (Day 17)

How a real business can start using this agent in about an hour.

1. Copy `config/client.yaml` and fill in the business's details.
2. Load their data in the format in `DATA_SCHEMA.md`.
3. Set the model and keys in `.env`.
4. `docker compose up --build`
5. Connect their channel (WhatsApp / web chat / Telegram).

The rest of this page explains each step for the accountant or IT admin setting it up. **Switching to another business never needs a code change**: everything about the business is in its profile (a YAML file), and keys stay in `.env`.

## Prerequisites

| You need | Details |
|---|---|
| The books, in one of these forms | **Tally Prime XML export:** the Day Book (sales and receipt vouchers) exported as XML, one or more files in a folder. Menu names vary by version; in Tally Prime it is usually *Display More Reports → Day Book → Export → XML (Data Interchange)*. Up to 20 MB per file; split long periods. **Or CSV files** in the layout of [DATA_SCHEMA.md](DATA_SCHEMA.md): `customers.csv`, `invoices.csv`, `invoice_items.csv`, `payments.csv`. |
| Zoho Books (not connected yet) | A read-only importer exists ([app/ingest/zoho_books.py](app/ingest/zoho_books.py)) but is not wired to the agent. When it is, it needs an OAuth client with **read-only** scopes only: `ZohoBooks.invoices.READ`, `ZohoBooks.customerpayments.READ`, `ZohoBooks.contacts.READ`. Until then, export from Zoho to CSV. |
| The client's ledger names | Which Tally ledgers are sales, output CGST / SGST / IGST, cash and bank (see Configuration). |
| Who approves and who receives | The accountant's email (approves every report) and the owner's email (receives it after approval). |
| A model key (optional) | Without one the agent runs offline on fixed rules. With one, set `LLM_MODEL` and its key in `.env` ([.env.example](.env.example)). |

The agent only **reads** the books. It never changes Tally, Zoho or the export files, and it never sends a report without the accountant's approval.

## Configuration: the client profile

Copy [config/client.yaml](config/client.yaml) to a new file (e.g. `config/client_acme.yaml`) and edit it. [config/client_beta.yaml](config/client_beta.yaml) is a complete Tally example.

| Key | What it is |
|---|---|
| `client_id` | Short lowercase ID (`acme_retail`). Goes into file names, so two clients' reports never mix. |
| `company_name` | Shown on every report. |
| `financial_year_start` | First day of the financial year, `"04-01"` for April. Decides what "Q1" and "this quarter" mean. |
| `currency` | `INR` (the only one supported). |
| `report_recipient` | Who gets the report **after** approval. |
| `reporting.mis_frequency` | `weekly` (last 7 days) or `monthly` (the month); also sets the report title and the scheduled run. |
| `reporting.recipient_name` | Printed on the report ("For ..."). |
| `reporting.approval_email` | The accountant who approves; shown when a report is waiting. |
| `data.source`, `data.path` | `csv` or `tally_xml`, and the folder. Put a real client's books **outside this repo** (an absolute path, or a mounted folder in Docker): real data must never be committed. |
| `ledger_mappings` | For Tally: the client's own ledger names (below). |

**Mapping ledgers.** Every business names its ledgers differently, so list the exact names (case doesn't matter) as they appear in Tally:

```yaml
ledger_mappings:
  sales_accounts: ["Sales - Domestic", "Export Sales"]   # what counts as sales (before GST)
  cgst_ledgers: ["Output CGST 9%"]                         # GST collected, by type
  sgst_ledgers: ["Output SGST 9%"]
  igst_ledgers: ["Output IGST 18%"]
  cash_accounts: ["Cash on Hand"]                          # receipts into these are "Cash"
  bank_accounts: ["HDFC Current A/c"]                      # receipts into these are "Bank"
  ignore_ledgers: ["Round Off"]                            # on invoices, but not sales: no warning
```

How the mapping is used:
- Sales are taken only from the `sales_accounts` ledgers. An invoice with stock items uses the item lines instead.
- An invoice with **none** of the sales ledgers is skipped, and the check says which ledgers it had, so you can add the missing name.
- Any other ledger on an invoice (e.g. freight recovered) is **reported and not counted**, until you add it to `sales_accounts` or `ignore_ledgers`.

## Day 1 checklist

1. **Export the books.** Put the Tally XML files (or the four CSVs) in one folder, e.g. `/srv/mis/acme/`. Don't put real books inside this repo.
2. **Write the profile.** Copy `config/client.yaml`, then fill in the names, emails, financial year, frequency, `data` and `ledger_mappings`.
3. **Check it:**
   ```bash
   python scripts/check_client.py config/client_acme.yaml
   ```
   It prints the business, the report settings, how many customers / invoices / payments were imported, the dates covered, anything skipped or unmapped, and the latest month's sales. Fix the profile until it says `READY` with no warnings you don't expect. It reads only; nothing is sent.
4. **Compare one month with Tally.** Ask the agent "What was revenue last month?" and check the sales and GST against Tally's GST report for that month. They must match to the paisa.
5. **Set the keys** in `.env` (or the host's secret settings): the model key if used, Langfuse keys for tracing, and **`APPROVER_KEY`** so only the accountant can approve.
6. **Start it for this client:**
   ```bash
   MIS_CLIENT_CONFIG=config/client_acme.yaml uvicorn app.api:app
   ```
   In Docker, set `MIS_CLIENT_CONFIG` in `.env` and mount the books folder read-only (e.g. `- /srv/mis/acme:/srv/mis/acme:ro` under `volumes` in `docker-compose.yml`).
7. **Run the smoke test:** `python scripts/smoke_test.py <url>`. It asks a question, checks that changes are refused, then builds a report and rejects it.
8. **First real report.** Ask for the MIS report. The accountant reviews the PDF in the chat page and approves or rejects it. Delivery is simulated until a real email or WhatsApp channel is connected.

One running agent serves one client. For a second client, run a second instance with its own `MIS_CLIENT_CONFIG`.

## Swap test

The same code runs for two synthetic clients. The only thing that changes is the profile:

| | Alpha ([config/client.yaml](config/client.yaml)) | Beta ([config/client_beta.yaml](config/client_beta.yaml)) |
|---|---|---|
| Business | Alpha Synthetic Traders Pvt Ltd, FMCG wholesale, Hyderabad | Beta Synthetic Services LLP, IT services, Bengaluru |
| Books | CSVs in `data/` (calendar 2025) | Two Tally XML day-book exports in `data/clients/beta/` (April–September 2026), from `scripts/generate_client_beta.py` |
| Sales ledgers | Stock items with costs | `Consulting Fees - Domestic`, `Export of Services (LUT)`, `AMC Income` |
| GST ledgers | CGST / SGST / IGST columns | `Duties - Central Tax`, `Duties - State Tax`, `Duties - Integrated Tax` |
| Report | Weekly, to owner@example.com | Monthly, to partners@beta.example.com |

```bash
python scripts/check_client.py config/client_beta.yaml
MIS_CLIENT_CONFIG=config/client_beta.yaml uvicorn app.api:app
```

**Result.** [tests/test_client_swap.py](tests/test_client_swap.py) checks it on every push (26 tests):

- **Beta's figures come from Beta's sales ledgers.** The test adds up Beta's sales and GST ledgers straight from the XML, without the importer. "What was revenue last month?" (August 2026) matches to the paisa.
  - The planted `Travel Expenses Recovered` ledger is reported and not counted.
  - The cancelled voucher is left out.
  - Margin is "not available": services, with no stock costs. It is never shown as 0.
- **Beta's report uses Beta's branding and dates.** The PDF is `mis_beta_services_2026-09-01_2026-09-30.pdf`, titled "Monthly MIS Report", with Beta's name and recipient. It still waits for the accountant at `books@beta.example.com`.
- **No leaks from Alpha.** Beta's PDF has none of Alpha's name, recipient or 50 customer names. The two clients never share a PDF or a chart file.
- **No client details in the code.** No company name, ID, email or ledger name from either profile appears anywhere in `app/`.
- **The financial year is from the profile.** Changing `financial_year_start` to January makes April–June "Q2".
- **Alpha is unchanged.** Its figures, the 30 evals (100%) and the other tests are the same.
- **A broken profile stops with a plain reason.** For example "only INR is supported". It never falls back to another client's books.

## Known limits

- **"Year to date"** starts on 1 January, not at the start of the financial year. Ask for "Q1" or a month for financial-year periods.
- **Customer IDs** for Tally books (C001…) are given in name order on each import, so they can change when new customers appear. Ask by name when in doubt.
- **Tally sales vouchers have no cost of goods,** so gross margin is "not available" until stock costs are imported.
- **Expenses, purchases and bank balances** aren't imported yet. `cash_accounts` and `bank_accounts` only label receipts for now.
- **Zoho Books** isn't connected yet (see Prerequisites).
