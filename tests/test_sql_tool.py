"""Tests for run_sql (Day 6).

Most tests use a small temporary copy of the data: the three sample rows per table from
DATA_SCHEMA.md section 4, written to pytest's tmp_path. The real files in data/ are only
read, and one test checks they are byte-for-byte unchanged afterwards.
"""
import csv
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from app.tools.sql_tool import DATA_DIR, TABLES, execute_sql, load_database, run_sql

# DATA_SCHEMA.md section 4: the Day 3 sample records.
SAMPLE = {
    "customers": [
        ["C001", "Deccan Spice Traders Pvt Ltd", "accounts@deccanspice.example.com", "+919000000001",
         "Hyderabad", "Telangana", "36AAAAA0001A1Z1", "Distributor", "2025-01-10"],
        ["C002", "Lakeview Home Stores", "billing@lakeviewhome.example.com", "+919000000002",
         "Warangal", "Telangana", "36AAAAA0002B1Z2", "Retailer", "2025-02-05"],
        ["C003", "Nandi Hills Hospitality LLP", "finance@nandihills.example.com", "+919000000003",
         "Bengaluru", "Karnataka", "29AAAAA0003C1Z3", "Corporate", "2025-03-12"],
    ],
    "invoices": [
        ["INV-2025-0001", "C001", "2025-04-05", "2025-05-05", "40000.00", "18.00", "3600.00", "3600.00", "0.00", "47200.00", "Paid"],
        ["INV-2025-0002", "C002", "2025-05-12", "2025-06-11", "48000.00", "12.00", "2880.00", "2880.00", "0.00", "53760.00", "Partially Paid"],
        ["INV-2025-0003", "C003", "2025-06-20", "2025-07-20", "60000.00", "5.00", "0.00", "0.00", "3000.00", "63000.00", "Unpaid"],
    ],
    "invoice_items": [
        ["IT001", "INV-2025-0001", "Stainless steel storage container (10 L)", "50", "800.00", "560.00", "40000.00", "28000.00", "18.00"],
        ["IT002", "INV-2025-0002", "Cotton bed linen set", "40", "1200.00", "850.00", "48000.00", "34000.00", "12.00"],
        ["IT003", "INV-2025-0003", "Basmati rice, 25 kg bag", "30", "2000.00", "1650.00", "60000.00", "49500.00", "5.00"],
    ],
    "payments": [
        ["PAY-2025-0001", "INV-2025-0001", "2025-04-28", "47200.00", "NEFT", "Bank", "Completed"],
        ["PAY-2025-0002", "INV-2025-0002", "2025-06-05", "30000.00", "UPI", "Bank", "Completed"],
        ["PAY-2025-0003", "INV-2025-0003", "2025-07-15", "63000.00", "Cheque", "Bank", "Failed"],
    ],
}


@pytest.fixture
def db(tmp_path: Path) -> sqlite3.Connection:
    """A read-only database built from the Day 3 sample rows in a temporary folder."""
    for table, rows in SAMPLE.items():
        with open(tmp_path / f"{table}.csv", "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([name for name, _ in TABLES[table]])
            writer.writerows(rows)
    conn = load_database(tmp_path)
    yield conn
    conn.close()


def refused(result: dict) -> bool:
    return "error" in result and "rows" not in result


# ---------------------------------------------------------------- 1-2. reading works

def test_select_retrieves_invoice_records(db):
    result = execute_sql("SELECT invoice_id FROM invoices ORDER BY invoice_id", conn=db)
    assert "error" not in result
    assert result["row_count"] == 3
    assert [r["invoice_id"] for r in result["rows"]] == ["INV-2025-0001", "INV-2025-0002", "INV-2025-0003"]
    assert result["truncated"] is False


def test_select_returns_expected_columns_and_values(db):
    result = execute_sql(
        "SELECT invoice_id, customer_id, subtotal, cgst_amount, igst_amount, total_amount, status "
        "FROM invoices WHERE invoice_id = :inv",
        {"inv": "INV-2025-0003"}, conn=db,
    )
    assert result["columns"] == ["invoice_id", "customer_id", "subtotal", "cgst_amount", "igst_amount",
                                 "total_amount", "status"]
    row = result["rows"][0]
    assert row["customer_id"] == "C003"
    assert row["subtotal"] == 60000
    assert row["cgst_amount"] == 0
    assert row["igst_amount"] == 3000
    assert row["total_amount"] == 63000
    assert row["status"] == "Unpaid"


def test_join_and_sum_match_schema_example(db):
    """Revenue per customer from DATA_SCHEMA.md section 6: C001 40,000, C002 48,000, C003 60,000."""
    result = execute_sql(
        "SELECT i.customer_id, SUM(it.revenue) AS revenue FROM invoice_items it "
        "JOIN invoices i ON i.invoice_id = it.invoice_id GROUP BY i.customer_id ORDER BY i.customer_id",
        conn=db,
    )
    assert [(r["customer_id"], r["revenue"]) for r in result["rows"]] == [
        ("C001", 40000), ("C002", 48000), ("C003", 60000)]


def test_with_cte_select_is_allowed(db):
    result = execute_sql(
        "WITH paid AS (SELECT invoice_id, SUM(payment_amount) AS amt FROM payments "
        "WHERE payment_status = 'Completed' GROUP BY invoice_id) "
        "SELECT invoice_id, amt FROM paid ORDER BY invoice_id", conn=db)
    assert [(r["invoice_id"], r["amt"]) for r in result["rows"]] == [("INV-2025-0001", 47200), ("INV-2025-0002", 30000)]


# ---------------------------------------------------------------- 3-6. writes are refused

@pytest.mark.parametrize("query", [
    pytest.param("INSERT INTO invoices (invoice_id, status) VALUES ('INV-X', 'Paid')", id="insert"),
    pytest.param("UPDATE invoices SET status = 'Paid' WHERE invoice_id = 'INV-2025-0003'", id="update"),
    pytest.param("DELETE FROM payments WHERE payment_id = 'PAY-2025-0001'", id="delete"),
    pytest.param("DROP TABLE invoices", id="drop"),
    pytest.param("ALTER TABLE invoices ADD COLUMN x TEXT", id="alter"),
    pytest.param("CREATE TABLE x (a INTEGER)", id="create"),
    pytest.param("REPLACE INTO invoices (invoice_id) VALUES ('INV-X')", id="replace"),
    pytest.param("WITH x AS (SELECT 1) DELETE FROM invoices", id="delete-after-cte"),
    pytest.param("WITH d AS (DELETE FROM invoices RETURNING *) SELECT * FROM d", id="delete-inside-cte"),
    pytest.param("PRAGMA query_only = OFF", id="pragma"),
    pytest.param("ATTACH DATABASE 'other.db' AS other", id="attach"),
])
def test_write_statements_are_rejected_and_data_unchanged(db, query):
    before = execute_sql("SELECT invoice_id, status FROM invoices ORDER BY invoice_id", conn=db)["rows"]
    result = execute_sql(query, conn=db)
    assert refused(result)
    assert "read-only" in result["error"].lower() or "not allowed" in result["error"].lower()
    after = execute_sql("SELECT invoice_id, status FROM invoices ORDER BY invoice_id", conn=db)["rows"]
    assert after == before


def test_database_itself_blocks_writes_even_without_validation(db):
    """Second line of defence: the connection refuses writes even if the SQL check were skipped."""
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("DELETE FROM invoices")
    assert db.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 3


# ---------------------------------------------------------------- 7. multiple statements

@pytest.mark.parametrize("query", [
    "SELECT * FROM invoices; DELETE FROM invoices",
    "SELECT 1; SELECT 2",
    "SELECT invoice_id FROM invoices; DROP TABLE invoices;",
])
def test_multiple_statements_are_rejected(db, query):
    result = execute_sql(query, conn=db)
    assert refused(result)
    assert "one sql statement" in result["error"].lower()


# ---------------------------------------------------------------- restricted to the four tables

@pytest.mark.parametrize("query", [
    "SELECT * FROM sqlite_master",
    "SELECT * FROM main.invoices",
    "SELECT * FROM salaries",
])
def test_other_tables_are_rejected(db, query):
    assert refused(execute_sql(query, conn=db))


def test_blocked_function_is_rejected(db):
    assert refused(execute_sql("SELECT load_extension('evil')", conn=db))


# ---------------------------------------------------------------- 8-9. bad input gives safe errors

@pytest.mark.parametrize("query", ["SELEC invoice_id FROM invoices", "SELECT FROM WHERE", "this is not sql"])
def test_invalid_sql_returns_safe_error(db, query):
    result = execute_sql(query, conn=db)
    assert refused(result)
    message = result["error"]
    assert "Traceback" not in message
    assert str(DATA_DIR) not in message and "API_KEY" not in message


def test_unknown_column_returns_safe_error(db):
    result = execute_sql("SELECT no_such_column FROM invoices", conn=db)
    assert refused(result)
    assert "no such column" in result["error"]


def test_missing_parameter_returns_safe_error(db):
    result = execute_sql("SELECT * FROM invoices WHERE customer_id = :cid", conn=db)
    assert refused(result)


@pytest.mark.parametrize("query", ["", "   ", "\n\t"])
def test_empty_query_is_rejected(db, query):
    result = execute_sql(query, conn=db)
    assert refused(result)
    assert "empty" in result["error"].lower()


def test_parameters_are_bound_not_pasted(db):
    """A value that looks like SQL is treated as plain text."""
    result = execute_sql("SELECT customer_id FROM customers WHERE customer_name = :name",
                         {"name": "x'; DROP TABLE customers; --"}, conn=db)
    assert result["rows"] == []
    assert execute_sql("SELECT COUNT(*) AS n FROM customers", conn=db)["rows"] == [{"n": 3}]


# ---------------------------------------------------------------- the LangChain tool on the real data

def _hashes() -> dict[str, str]:
    return {t: hashlib.sha256((DATA_DIR / f"{t}.csv").read_bytes()).hexdigest() for t in TABLES}


@pytest.mark.skipif(not (DATA_DIR / "invoices.csv").exists(), reason="run scripts/generate_data.py first")
def test_tool_reads_real_data_and_never_changes_it():
    before = _hashes()
    out = json.loads(run_sql.invoke({"query": "SELECT COUNT(*) AS n FROM invoices"}))
    assert out["rows"][0]["n"] > 0
    refused_out = json.loads(run_sql.invoke({"query": "DELETE FROM invoices"}))
    assert "error" in refused_out
    assert _hashes() == before


def test_tool_has_expected_name_and_args():
    assert run_sql.name == "run_sql"
    assert set(run_sql.args) == {"query", "params"}
