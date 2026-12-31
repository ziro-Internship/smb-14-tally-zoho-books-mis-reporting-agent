"""Day 17: client adoption and the swap test.

The same code runs for two synthetic clients that differ only in their profile:
- Alpha (config/client.yaml): CSV books, weekly report, calendar 2025;
- Beta (config/client_beta.yaml): Tally XML exports with its own ledger names, monthly report, Apr-Sep 2026.

Beta's expected figures are recomputed here straight from its XML with ElementTree, independently of
the importer and compute_kpis.
"""
import csv
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from reportlab import rl_config

from app.client import ClientConfigError, load_books, load_client
from app.graph import build_graph
from app.ingest.tally_xml import parse_tally_xml
from app.llm import OfflineLLM
from app.tools import chart_tool, delivery_tool, report_tool
from app.tools.report_tool import format_inr
from app.tools.sql_tool import execute_sql

ROOT = Path(__file__).resolve().parents[1]
ALPHA, BETA = ROOT / "config" / "client.yaml", ROOT / "config" / "client_beta.yaml"


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(chart_tool, "OUTPUT_DIR", tmp_path / "charts")
    monkeypatch.setattr(report_tool, "OUTPUT_DIR", tmp_path / "reports")
    monkeypatch.setattr(delivery_tool, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(rl_config, "pageCompression", 0)   # keep PDF text readable for the checks
    monkeypatch.delenv("MIS_REPORT_DATE", raising=False)
    return tmp_path


@pytest.fixture
def beta(monkeypatch):
    monkeypatch.setenv("MIS_CLIENT_CONFIG", "config/client_beta.yaml")
    return load_client()


def ask(question: str, thread: str) -> dict:
    return build_graph(OfflineLLM()).invoke({"messages": [("user", question)]},
                                            config={"configurable": {"thread_id": thread}})


# ---------------------------------------------------------------- Beta's figures, straight from the XML

def beta_xml_totals() -> dict[str, dict[str, Decimal]]:
    """Per month: sales from Beta's mapped sales ledgers and GST from its mapped GST ledgers, for
    vouchers that are not cancelled. Written separately from the importer on purpose."""
    profile = yaml.safe_load(BETA.read_text(encoding="utf-8"))["ledger_mappings"]
    sales = set(profile["sales_accounts"])
    gst = set(profile["cgst_ledgers"] + profile["sgst_ledgers"] + profile["igst_ledgers"])
    totals: dict[str, dict[str, Decimal]] = defaultdict(lambda: {"sales": Decimal("0"), "gst": Decimal("0")})
    for file in sorted((ROOT / "data" / "clients" / "beta").glob("*.xml")):
        for v in ET.parse(file).getroot().iter("VOUCHER"):
            if v.findtext("VOUCHERTYPENAME") != "Sales" or v.findtext("ISCANCELLED") == "Yes":
                continue
            month = f"{v.findtext('DATE')[:4]}-{v.findtext('DATE')[4:6]}"
            for e in v.findall("ALLLEDGERENTRIES.LIST"):
                name, amount = e.findtext("LEDGERNAME"), abs(Decimal(e.findtext("AMOUNT")))
                if name in sales:
                    totals[month]["sales"] += amount
                elif name in gst:
                    totals[month]["gst"] += amount
    return totals


def alpha_names() -> set[str]:
    with open(ROOT / "data" / "customers.csv", newline="", encoding="utf-8") as f:
        return {row["customer_name"] for row in csv.DictReader(f)}


def pdf_text(path: str) -> str:
    raw = Path(path).read_bytes().decode("latin-1")
    return " ".join(re.findall(r"\((.*?)\)\s*Tj", raw))


# ---------------------------------------------------------------- the two profiles

def test_both_profiles_are_valid_and_really_different():
    alpha, beta = load_client(ALPHA), load_client(BETA)
    assert (alpha.client_id, beta.client_id) == ("alpha_traders", "beta_services")
    assert alpha.company_name != beta.company_name
    assert (alpha.reporting.mis_frequency, beta.reporting.mis_frequency) == ("weekly", "monthly")
    assert (alpha.data.source, beta.data.source) == ("csv", "tally_xml")
    assert not set(alpha.ledger_mappings.sales_accounts) & set(beta.ledger_mappings.sales_accounts)
    assert alpha.report_recipient != beta.report_recipient


def test_the_mentors_original_keys_are_kept():
    raw = yaml.safe_load(ALPHA.read_text(encoding="utf-8"))
    for key in ("client_name", "business_type", "city", "language", "timezone", "contact_hours", "currency",
                "needs_approval", "report_recipient"):
        assert key in raw
    assert load_client(ALPHA).model_extra["needs_approval"] == ["send_message", "send_report"]


@pytest.mark.parametrize("change, problem", [
    ({"financial_year_start": "04-15"}, "financial_year_start"),
    ({"currency": "USD"}, "only INR"),
    ({"client_id": "Has Spaces"}, "client_id"),
    ({"reporting": {"mis_frequency": "daily"}}, "mis_frequency"),
    ({"data": {"source": "zoho_books"}}, "data.source"),
])
def test_a_wrong_profile_is_refused_with_a_plain_reason(tmp_path, change, problem):
    profile = {**yaml.safe_load(BETA.read_text(encoding="utf-8")), **change}
    path = tmp_path / "client.yaml"
    path.write_text(yaml.safe_dump(profile), encoding="utf-8")
    with pytest.raises(ClientConfigError, match=problem):
        load_client(path)


def test_a_broken_profile_never_falls_back_to_another_clients_books(tmp_path, monkeypatch):
    path = tmp_path / "client.yaml"
    path.write_text(yaml.safe_dump({"client_id": "gamma", "data": {"source": "csv", "path": "no/such/folder"}}),
                    encoding="utf-8")
    monkeypatch.setenv("MIS_CLIENT_CONFIG", str(path))
    result = execute_sql("SELECT COUNT(*) AS n FROM invoices")
    assert "error" in result and "rows" not in result      # no Alpha (or Beta) rows instead
    monkeypatch.setenv("MIS_CLIENT_CONFIG", str(tmp_path / "missing.yaml"))
    with pytest.raises(ClientConfigError, match="not found"):
        load_client()


# ---------------------------------------------------------------- Beta's books

def test_beta_import_uses_its_own_ledgers():
    books = load_books(load_client(BETA))
    assert len(books.tables["customers"]) == 10 and not books.skipped
    assert {r["item_name"] for r in books.tables["invoice_items"]} == {
        "Consulting Fees - Domestic", "Export of Services (LUT)", "AMC Income"}
    # The planted unmapped ledger is reported, and its amount is not counted as sales.
    assert len(books.warnings) == 1 and "Travel Expenses Recovered" in books.warnings[0]
    assert {r["account_type"] for r in books.tables["payments"]} == {"Bank", "Cash"}
    assert not {r["customer_name"] for r in books.tables["customers"]} & alpha_names()


def test_beta_figures_match_its_sales_ledgers(beta, out):
    expected = beta_xml_totals()["2026-08"]
    reply = ask("What was revenue last month?", "beta-aug")["messages"][-1].content
    assert "August 2026" in reply
    assert f"Sales (before GST): {format_inr(expected['sales'])}" in reply
    assert f"Output GST: {format_inr(expected['gst'])}" in reply
    assert "Gross margin: Not available" in reply          # services, no stock costs: never 0


def test_beta_quarters_follow_its_financial_year(beta, out):
    totals = beta_xml_totals()
    q1 = sum(totals[m]["sales"] for m in ("2026-04", "2026-05", "2026-06"))
    reply = ask("What was revenue in Q1?", "beta-q1")["messages"][-1].content
    assert "Q1 FY 2026-27" in reply and format_inr(q1) in reply


def test_a_january_financial_year_changes_what_q1_means(tmp_path, monkeypatch, out):
    profile = {**yaml.safe_load(BETA.read_text(encoding="utf-8")), "financial_year_start": "2026-01-01"}
    path = tmp_path / "client.yaml"
    path.write_text(yaml.safe_dump(profile), encoding="utf-8")
    monkeypatch.setenv("MIS_CLIENT_CONFIG", str(path))
    totals = beta_xml_totals()
    q2 = sum(totals[m]["sales"] for m in ("2026-04", "2026-05", "2026-06"))   # Apr-Jun is Q2 from January
    reply = ask("What was revenue in Q2?", "jan-fy")["messages"][-1].content
    assert "Q2 FY 2026" in reply and format_inr(q2) in reply


def test_beta_customer_questions_use_beta_customers(beta, out):
    reply = ask("Show me the top 3 customers by revenue this quarter", "beta-top")["messages"][-1].content
    names = {r["customer_name"] for r in load_books(beta).tables["customers"]}
    listed = re.findall(r"^\d\. (.+?) \(C\d{3}\)", reply, re.M)
    assert len(listed) == 3 and set(listed) <= names and not set(listed) & alpha_names()


# ---------------------------------------------------------------- the report: branding, dates, no leaks

def test_beta_report_has_beta_branding_dates_and_no_alpha_leaks(beta, out):
    result = ask("Generate the MIS report", "beta-report")
    pdf = result["pdf_path"]
    assert Path(pdf).name == "mis_beta_services_2026-09-01_2026-09-30.pdf"     # monthly, Beta's own file
    text = pdf_text(pdf)
    for expected in ("Monthly MIS Report", "Beta Synthetic Services LLP", "2026-09-01", "2026-09-30",
                     "Managing Partner, Beta Synthetic Services", format_inr(beta_xml_totals()["2026-09"]["sales"])):
        assert expected in text, expected
    alpha = load_client(ALPHA)
    for leak in (alpha.company_name, "Demo Client", "Weekly", alpha.report_recipient, *alpha_names()):
        assert leak not in text, leak
    reply = result["messages"][-1].content
    assert "partners@beta.example.com" in reply and "books@beta.example.com" in reply
    assert result["approval_status"] == "pending"                                  # still waits for a person


def test_alpha_and_beta_reports_never_share_files(out, monkeypatch):
    alpha = ask("Generate the MIS report", "alpha-report")
    monkeypatch.setenv("MIS_CLIENT_CONFIG", "config/client_beta.yaml")
    beta = ask("Generate the MIS report", "beta-report-2")
    assert alpha["pdf_path"] != beta["pdf_path"] and "mis_alpha_traders_" in alpha["pdf_path"]
    assert not set(alpha["chart_paths"]) & set(beta["chart_paths"])
    text = pdf_text(alpha["pdf_path"])
    assert "Alpha Synthetic Traders Pvt Ltd" in text and "Weekly MIS Report" in text
    assert "Beta Synthetic" not in text


def test_the_scheduled_run_follows_the_clients_frequency(beta, out):
    result = build_graph(OfflineLLM()).invoke({"messages": [], "source": "schedule"},
                                              config={"configurable": {"thread_id": "beta-schedule"}})
    assert result["query_plan"]["period"] == {"start": "2026-09-01", "end": "2026-09-30", "label": "September 2026"}


def test_alpha_is_unchanged_by_default(out):
    reply = ask("What was revenue in November?", "alpha-nov")["messages"][-1].content
    assert "INR 17,88,827.00" in reply


def test_no_client_details_are_written_in_the_code():
    """Switching clients needs zero code edits: no profile's names, IDs, addresses or ledgers in app/."""
    needles = set()
    for path in (ALPHA, BETA):
        c = load_client(path)
        needles |= {c.client_id, c.company_name, c.report_recipient, c.reporting.recipient_name,
                    c.reporting.approval_email, *c.ledger_mappings.sales_accounts,
                    *c.ledger_mappings.bank_accounts, *c.ledger_mappings.cgst_ledgers}
    needles.discard("Demo Client")   # the documented default label when a profile has no name
    files = [p for p in (ROOT / "app").rglob("*") if p.suffix in {".py", ".md", ".html"}]
    for file in files:
        text = file.read_text(encoding="utf-8")
        for needle in needles:
            assert needle not in text, f"{needle!r} is written in {file.relative_to(ROOT)}"


# ---------------------------------------------------------------- the importer's ledger mapping

def _voucher(ledgers: str, kind: str = "Sales", number: str = "S-1") -> str:
    return (f"<ENVELOPE><VOUCHER><DATE>20260410</DATE><VOUCHERTYPENAME>{kind}</VOUCHERTYPENAME>"
            f"<VOUCHERNUMBER>{number}</VOUCHERNUMBER><PARTYLEDGERNAME>Party A</PARTYLEDGERNAME>{ledgers}"
            "</VOUCHER></ENVELOPE>")


def _entry(name: str, amount: str) -> str:
    return f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{name}</LEDGERNAME><AMOUNT>{amount}</AMOUNT></ALLLEDGERENTRIES.LIST>"


MAP = {"sales_accounts": ["Fees"], "cgst_ledgers": ["Central Tax"], "sgst_ledgers": ["State Tax"],
       "igst_ledgers": ["Integrated Tax"], "bank_accounts": ["Bank 1"], "cash_accounts": ["Cash"],
       "ignore_ledgers": ["Round Off"]}


def test_mapped_sales_and_gst_ledgers_are_used():
    rows = parse_tally_xml(_voucher(_entry("Party A", "-1180.00") + _entry("fees", "1000.00")
                                    + _entry("Central Tax", "90.00") + _entry("State Tax", "90.00")), ledgers=MAP)
    assert rows["invoice_items"][0]["revenue"] == Decimal("1000.00")
    assert (rows["invoices"][0]["cgst_amount"], rows["invoices"][0]["sgst_amount"]) == (Decimal("90.00"),) * 2
    assert rows["warnings"] == []


def test_a_sales_voucher_without_a_mapped_sales_ledger_is_skipped_with_the_reason():
    rows = parse_tally_xml(_voucher(_entry("Party A", "-500.00") + _entry("Sales @ 18%", "500.00")), ledgers=MAP)
    assert rows["invoices"] == [] and "sales_accounts" in rows["skipped"][0]["reason"]
    assert "Sales @ 18%" in rows["skipped"][0]["reason"]


def test_unmapped_ledgers_are_reported_not_counted():
    rows = parse_tally_xml(_voucher(_entry("Party A", "-1200.00") + _entry("Fees", "1000.00")
                                    + _entry("Freight", "200.00") + _entry("Round Off", "0.40")), ledgers=MAP)
    assert rows["invoice_items"][0]["revenue"] == Decimal("1000.00")
    assert rows["warnings"] == ["S-1: ledger 'Freight' is not in ledger_mappings, so it was not counted"]


def test_receipts_get_cash_or_bank_from_the_mapping():
    receipt = ("<ALLLEDGERENTRIES.LIST><LEDGERNAME>Party A</LEDGERNAME><AMOUNT>500.00</AMOUNT>"
               "<BILLALLOCATIONS.LIST><NAME>S-1</NAME><AMOUNT>500.00</AMOUNT></BILLALLOCATIONS.LIST>"
               "</ALLLEDGERENTRIES.LIST>")
    rows = parse_tally_xml(_voucher(receipt + _entry("Bank 1", "-500.00"), "Receipt", "R-1"), ledgers=MAP)
    assert rows["payments"][0]["account_type"] == "Bank"
    rows = parse_tally_xml(_voucher(receipt + _entry("Locker", "-500.00"), "Receipt", "R-2"), ledgers=MAP)
    assert rows["payments"][0]["account_type"] is None and "Locker" in rows["warnings"][0]


def test_without_a_mapping_the_day13_behaviour_is_unchanged():
    rows = parse_tally_xml(_voucher(_entry("Party A", "-1180.00") + _entry("Output CGST", "90.00")
                                    + _entry("Output SGST", "90.00")))
    assert rows["invoices"][0]["cgst_amount"] == Decimal("90.00") and rows["warnings"] == []


# ---------------------------------------------------------------- the onboarding check

@pytest.mark.parametrize("profile, expected, code", [
    ("config/client.yaml", "READY", 0),
    ("config/client_beta.yaml", "Travel Expenses Recovered", 0),
])
def test_check_client_reports_readiness(monkeypatch, capsys, profile, expected, code):
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import check_client
    monkeypatch.setenv("MIS_CLIENT_CONFIG", profile)   # main() sets it too; this way it is undone after
    monkeypatch.setattr(sys, "argv", ["check_client.py", profile])
    assert check_client.main() == code
    assert expected in capsys.readouterr().out


def test_check_client_stops_on_a_broken_profile(monkeypatch, capsys, tmp_path):
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import check_client
    bad = tmp_path / "bad.yaml"
    bad.write_text("client_id: gamma\ncurrency: USD\n", encoding="utf-8")
    monkeypatch.setenv("MIS_CLIENT_CONFIG", str(bad))
    monkeypatch.setattr(sys, "argv", ["check_client.py", str(bad)])
    assert check_client.main() == 1
    assert "NOT READY" in capsys.readouterr().out
