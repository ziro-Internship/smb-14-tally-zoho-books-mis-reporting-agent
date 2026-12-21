# SMB-14 · Tally / Zoho Books MIS Reporting Agent

> Answers small business owners' questions about their Tally / Zoho Books data in plain English and sends MIS reports automatically. Every number is calculated by tested Python tools.

Built in the **Ziro.digital 20-Day Agent Internship**.

## Who uses it
Owners, founders and operations or finance heads of Indian small businesses (₹2–50 Cr turnover) that keep their books in Tally Prime or Zoho Books. The data is there, but getting answers out of it depends on the accountant. A simple question like "Which customer gave the highest margin this quarter?" takes 2–5 days. Weekly MIS reports are built by hand in Excel (4–8 hours each time), often arrive late and contain copy-paste errors. Overdue payments and cash problems are spotted too late. This agent answers those questions in plain English within a minute and sends the MIS reports automatically. Python tools calculate every number, and the AI only adds the commentary. Full detail in [PROBLEM.md](PROBLEM.md).

## What it does
- **Answers financial questions in plain language:** sales, expenses, receivables, payables and cash for any period.
- **Builds a weekly MIS report** with key numbers, changes from last period and short commentary.
- **Flags what needs attention:** overdue customers, unusual spending and big swings compared with last period.

**How the numbers stay correct:** every figure is calculated by tested Python tools in `app/tools/`. The LLM only picks which tool to call and writes the commentary. It never does the maths itself.

## How it works
<Short explanation + the graph diagram from DESIGN.md.>

```
START -> agent -> (tool call?) -> approval -> tools -> agent -> END
```

## Run it
```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env            # add your model + key (optional: works offline without)
python scripts/generate_data.py --rows 200
python -m app.graph             # chat in the terminal
uvicorn app.api:app --reload    # or run the API on http://localhost:8000
```

## Tests and evals
```bash
pytest -q
python evals/run_evals.py       # writes evals/report.md
```

## Deploy
```bash
docker compose up --build
```
Live demo: <link> · Demo video: <link>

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
| `EVALS.md`, `evals/` | Test conversations and pass rate | 14-15 |
| `Dockerfile`, `docker-compose.yml` | Deploy | 16 |
| `ADOPTION.md`, `config/client.yaml` | Adoption kit | 17 |

## Rules
- Never commit `.env`, API keys or real people's data.
- Synthetic data only: never real company books.
- The LLM never calculates numbers. Python tools do all financial maths.
- Risky actions (messages, payments) wait for a human "yes".
