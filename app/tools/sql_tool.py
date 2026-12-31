"""run_sql: read-only SQL over the synthetic accounting data (Day 6).

How it works (see DESIGN.md sections 6 and 12):
1. The four CSV tables in data/ (DATA_SCHEMA.md) are loaded once into an in-memory SQLite
   database. The CSV files are only ever opened for reading.
2. Every query is checked with SQLGlot before it runs: exactly one statement, a SELECT
   (or a WITH ... SELECT, or a UNION of SELECTs), nothing that writes anywhere inside it,
   and only the four approved tables.
3. The database itself is locked as a second line of defence: PRAGMA query_only = ON, plus
   a SQLite authorizer that allows nothing except reading the approved tables.
4. Values from the user go in `params` as :named placeholders, never pasted into the SQL.

The tool returns the real rows from the database. It never calculates KPIs: that is
compute_kpis' job (Day 7), so there is one definition of every financial number.
"""
import csv
import json
import logging
import math
import re
import sqlite3
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import sqlglot
from langchain_core.tools import tool
from sqlglot import exp

log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
MAX_ROWS = 1000          # never return more than this many rows
TIMEOUT_SECONDS = 5      # stop any query that runs longer than this

# The only tables run_sql can read, with columns and types from DATA_SCHEMA.md.
# DECIMAL columns get SQLite's NUMERIC affinity, so amounts compare and sum as numbers.
TABLES: dict[str, list[tuple[str, str]]] = {
    "customers": [
        ("customer_id", "VARCHAR(10) PRIMARY KEY"), ("customer_name", "VARCHAR(150)"),
        ("email", "VARCHAR(150)"), ("phone", "VARCHAR(15)"), ("city", "VARCHAR(80)"),
        ("state", "VARCHAR(50)"), ("gstin", "VARCHAR(15)"), ("customer_type", "VARCHAR(20)"),
        ("created_at", "DATE"),
    ],
    "invoices": [
        ("invoice_id", "VARCHAR(20) PRIMARY KEY"), ("customer_id", "VARCHAR(10)"),
        ("invoice_date", "DATE"), ("due_date", "DATE"), ("subtotal", "DECIMAL(12,2)"),
        ("gst_rate", "DECIMAL(5,2)"), ("cgst_amount", "DECIMAL(12,2)"), ("sgst_amount", "DECIMAL(12,2)"),
        ("igst_amount", "DECIMAL(12,2)"), ("total_amount", "DECIMAL(12,2)"), ("status", "VARCHAR(20)"),
    ],
    "invoice_items": [
        ("item_id", "VARCHAR(10) PRIMARY KEY"), ("invoice_id", "VARCHAR(20)"), ("item_name", "VARCHAR(150)"),
        ("quantity", "INTEGER"), ("unit_price", "DECIMAL(12,2)"), ("cost_price", "DECIMAL(12,2)"),
        ("revenue", "DECIMAL(12,2)"), ("cost_amount", "DECIMAL(12,2)"), ("gst_rate", "DECIMAL(5,2)"),
    ],
    "payments": [
        ("payment_id", "VARCHAR(20) PRIMARY KEY"), ("invoice_id", "VARCHAR(20)"), ("payment_date", "DATE"),
        ("payment_amount", "DECIMAL(12,2)"), ("payment_mode", "VARCHAR(20)"), ("account_type", "VARCHAR(20)"),
        ("payment_status", "VARCHAR(20)"),
    ],
}
ALLOWED_TABLES = frozenset(TABLES)

# Anything in this list, anywhere in the query tree, means the query could change something.
WRITE_NODES = (
    exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Drop, exp.Alter,
    exp.TruncateTable, exp.Command, exp.Pragma, exp.Attach, exp.Detach, exp.Transaction,
    exp.Commit, exp.Rollback, exp.Into,
)
READ_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)
BLOCKED_FUNCTIONS = frozenset({"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer"})


class UnsafeQueryError(ValueError):
    """The query was refused before it reached the database. The message is safe to show."""


# ---------------------------------------------------------------- checking the SQL

def validate_sql(query: str) -> None:
    """Raise UnsafeQueryError unless `query` is one read-only SELECT on the approved tables."""
    if not isinstance(query, str) or not query.strip():
        raise UnsafeQueryError("The query is empty. Send one SELECT statement.")
    try:
        statements = [s for s in sqlglot.parse(query, read="sqlite") if s is not None]
    except sqlglot.errors.ParseError:
        raise UnsafeQueryError("The query is not valid SQL.") from None
    if len(statements) != 1:
        raise UnsafeQueryError("Only one SQL statement is allowed per query.")

    tree = statements[0]
    if not isinstance(tree, READ_ROOTS) or any(isinstance(node, WRITE_NODES) for node in tree.walk()):
        raise UnsafeQueryError("Only read-only SELECT queries are allowed.")

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        if table.args.get("db") or table.args.get("catalog"):
            raise UnsafeQueryError(f"Use the table name on its own, e.g. {name}, without a database prefix.")
        if name not in ALLOWED_TABLES and name not in cte_names:
            raise UnsafeQueryError(f"Table '{table.name}' is not available. Allowed: {', '.join(sorted(ALLOWED_TABLES))}.")
    for func in tree.find_all(exp.Anonymous):
        if str(func.name).lower() in BLOCKED_FUNCTIONS:
            raise UnsafeQueryError(f"The function {func.name}() is not allowed.")


PARAM_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
MAX_PARAMS = 20
MAX_PARAM_LENGTH = 1000


def validate_params(params: Any) -> dict[str, Any]:
    """Day 11: check query parameters before they are bound. Values are bound by sqlite3, never pasted
    into the SQL, but they must still be plain values: a name, a date, an amount. Returns the dict."""
    if params is None:
        return {}
    if not isinstance(params, dict):
        raise UnsafeQueryError("Parameters must be given as names and values, e.g. {\"cid\": \"C001\"}.")
    if len(params) > MAX_PARAMS:
        raise UnsafeQueryError(f"At most {MAX_PARAMS} parameters are allowed.")
    for name, value in params.items():
        if not isinstance(name, str) or not PARAM_NAME.match(name):
            raise UnsafeQueryError("Parameter names must be letters, digits or _ (and not start with a digit).")
        if value is None or isinstance(value, (bool, int)):
            continue
        if isinstance(value, float):
            if not math.isfinite(value):
                raise UnsafeQueryError(f"Parameter '{name}' must be a finite number.")
            continue
        if isinstance(value, str):
            if len(value) > MAX_PARAM_LENGTH:
                raise UnsafeQueryError(f"Parameter '{name}' is too long (at most {MAX_PARAM_LENGTH} characters).")
            if "\x00" in value:
                raise UnsafeQueryError(f"Parameter '{name}' contains an invalid character.")
            continue
        raise UnsafeQueryError(f"Parameter '{name}' must be text, a number, true/false or empty.")
    return params


# ---------------------------------------------------------------- the read-only database

def _authorizer(action: int, arg1, arg2, _db, _trigger) -> int:
    """SQLite asks this before every operation. Allow reading the approved tables, nothing else."""
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_OK if (arg1 or "").lower() in ALLOWED_TABLES else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_DENY if (arg2 or "").lower() in BLOCKED_FUNCTIONS else sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def load_database(data_dir: Path | str = DATA_DIR) -> sqlite3.Connection:
    """Build an in-memory, read-only SQLite copy of the four CSV tables in `data_dir`."""
    data_dir = Path(data_dir)
    tables = {}
    for table in TABLES:
        path = data_dir / f"{table}.csv"
        if not path.exists():
            raise FileNotFoundError(f"{table}.csv not found. Run: python scripts/generate_data.py --rows 200")
        with open(path, newline="", encoding="utf-8") as f:  # read-only: the CSV is never written
            tables[table] = list(csv.DictReader(f))
    return database_from_tables(tables)


def database_from_tables(tables: dict[str, list[dict[str, Any]]]) -> sqlite3.Connection:
    """Day 17: the same read-only database from rows already read (CSV files or a Tally import)."""
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    for table, columns in TABLES.items():
        names = [name for name, _ in columns]
        conn.execute(f"CREATE TABLE {table} ({', '.join(f'{n} {t}' for n, t in columns)})")
        rows = [[_cell(row.get(n)) for n in names] for row in tables.get(table, [])]
        conn.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' for _ in names)})", rows)
    conn.commit()
    conn.execute("PRAGMA query_only = ON")   # the database refuses all writes from here on
    conn.set_authorizer(_authorizer)         # and every statement is checked by _authorizer
    return conn


def _cell(value: Any) -> Any:
    if value is None or value == "":
        return None
    return str(value) if isinstance(value, Decimal) else value


_connections: dict[tuple, sqlite3.Connection] = {}
_lock = threading.Lock()


def _get_default_connection() -> sqlite3.Connection:
    """The active client's books (Day 17: the client profile names them; one database per client)."""
    from app.client import load_books, load_client

    config = load_client()
    key = (config.client_id, config.data.source, str(config.data_path.resolve()))
    if key not in _connections:
        _connections[key] = database_from_tables(load_books(config).tables)
    return _connections[key]


# ---------------------------------------------------------------- running a query

def execute_sql(query: str, params: dict[str, Any] | None = None,
                conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """Validate and run one read-only query. For Python callers (compute_kpis, tests).

    Returns {"columns", "rows" (list of dicts), "row_count", "truncated"} on success,
    or {"error": "<safe message>"} on failure. It never raises for a bad query.
    """
    try:
        validate_sql(query)
        params = validate_params(params)
    except UnsafeQueryError as e:
        log.warning("run_sql refused a query: %s", e)
        return {"error": str(e)}

    with _lock:
        try:
            db = conn or _get_default_connection()
        except FileNotFoundError as e:
            return {"error": str(e)}
        except Exception:
            log.exception("run_sql could not load the database")
            return {"error": "The accounting data could not be loaded."}

        deadline = time.monotonic() + TIMEOUT_SECONDS
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
        try:
            cursor = db.execute(query, params or {})
            columns = [d[0] for d in cursor.description or []]
            fetched = cursor.fetchmany(MAX_ROWS + 1)
        except sqlite3.DatabaseError as e:
            log.warning("run_sql query failed: %s", e)
            if "interrupted" in str(e):
                return {"error": f"The query took longer than {TIMEOUT_SECONDS} seconds and was stopped."}
            if "not authorized" in str(e) or "readonly" in str(e):
                return {"error": "The query uses an operation that is not allowed. Only plain read-only "
                                 "SELECTs on customers, invoices, invoice_items and payments can run."}
            return {"error": f"The database could not run this query: {e}"}
        except Exception:  # anything unexpected: log the details, show a safe message
            log.exception("run_sql failed")
            return {"error": "The query could not be run. Check the SQL and the parameters."}
        finally:
            db.set_progress_handler(None, 0)

    truncated = len(fetched) > MAX_ROWS
    rows = [dict(zip(columns, row)) for row in fetched[:MAX_ROWS]]
    return {"columns": columns, "rows": rows, "row_count": len(rows), "truncated": truncated}


@tool
def run_sql(query: str, params: dict[str, Any] | None = None) -> str:
    """Run ONE read-only SELECT query on the accounting data and return the real rows as JSON.

    Tables: customers, invoices, invoice_items, payments (columns as in DATA_SCHEMA.md).
    Put values from the user in `params` and refer to them as :name in the query, e.g.
    query="SELECT invoice_id, total_amount FROM invoices WHERE customer_id = :cid", params={"cid": "C001"}.
    At most 1000 rows are returned. Writes, multiple statements and other tables are refused.
    Do not calculate KPIs here: pass the rows to compute_kpis.
    """
    return json.dumps(execute_sql(query, params), ensure_ascii=False, default=str)
