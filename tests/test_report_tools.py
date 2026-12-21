"""Tests for make_chart, generate_mis_pdf and send_report (Day 7).

Every file is written to pytest's tmp_path: the fixture below points all three tools' output
folders there, so tests never write into the project's outputs/ folder.
"""
import json
import os

import pytest
from reportlab import rl_config

import app.tools.chart_tool as chart_tool
import app.tools.delivery_tool as delivery_tool
import app.tools.report_tool as report_tool
from app.tools import NEEDS_APPROVAL, TOOLS
from app.tools.chart_tool import ChartInputError, charts_for_kpis, draw_chart, make_chart
from app.tools.delivery_tool import deliver_report, record_decision, request_approval, send_report
from app.tools.report_tool import ReportInputError, build_mis_pdf, format_inr, generate_mis_pdf
from tests.test_tools import kpis  # Day 3 worked example: revenue 1,48,000, margin 24.66%

PNG = b"\x89PNG"


@pytest.fixture(autouse=True)
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(chart_tool, "OUTPUT_DIR", tmp_path / "charts")
    monkeypatch.setattr(report_tool, "OUTPUT_DIR", tmp_path / "reports")
    monkeypatch.setattr(delivery_tool, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(rl_config, "pageCompression", 0)  # keep PDF text readable for the checks below
    return tmp_path


def pdf_text(path) -> bytes:
    return open(path, "rb").read()


# ================================================================ make_chart

def test_sales_trend_chart_is_saved(out):
    result = draw_chart("sales_trend", kpis()["sales_trend"])
    assert result["path"].startswith(str(out / "charts"))
    assert open(result["path"], "rb").read(4) == PNG


def test_top_customers_chart_is_saved():
    result = draw_chart("top_customers", kpis()["top_customers"])
    assert open(result["path"], "rb").read(4) == PNG


def test_both_charts_from_kpis():
    result = charts_for_kpis(kpis())
    assert len(result["paths"]) == 2 and result["skipped"] == {}
    assert all(os.path.isfile(p) for p in result["paths"])


def test_empty_data_gives_no_chart_and_a_reason(out):
    result = draw_chart("sales_trend", [])
    assert result["path"] is None and "No data" in result["reason"]
    assert not (out / "charts").exists() or not any((out / "charts").iterdir())


def test_zero_revenue_period_skips_both_charts():
    result = charts_for_kpis(kpis(period=("2025-01-01", "2025-01-31")))
    assert result["paths"] == [] and set(result["skipped"]) == {"sales_trend", "top_customers"}


def test_not_available_values_are_left_out_not_plotted_as_zero():
    assert draw_chart("top_customers", [{"customer_id": "C001", "revenue": None}])["path"] is None


def test_same_data_gives_same_file_name():
    data = kpis()["top_customers"]
    assert draw_chart("top_customers", data)["path"] == draw_chart("top_customers", data)["path"]


@pytest.mark.parametrize("kind, data", [
    ("pie", []),
    ("sales_trend", "not a list"),
    ("sales_trend", [{"date": "2025-04-05"}]),
    ("top_customers", [{"customer_id": "C001", "revenue": "lots"}]),
])
def test_bad_chart_input_is_rejected(kind, data):
    with pytest.raises(ChartInputError):
        draw_chart(kind, data)


def test_make_chart_tool_on_real_data():
    result = json.loads(make_chart.invoke({"period_start": "2025-04-01", "period_end": "2025-06-30"}))
    if "error" in result:
        pytest.skip(result["error"])
    assert len(result["paths"]) == 2 and all(os.path.isfile(p) for p in result["paths"])


# ================================================================ generate_mis_pdf

@pytest.mark.parametrize("value, text", [
    ("148000", "INR 1,48,000.00"), ("19223123.00", "INR 1,92,23,123.00"), ("100000", "INR 1,00,000.00"),
    ("999.5", "INR 999.50"), ("0", "INR 0.00"), (None, "Not available"),
])
def test_indian_rupee_format(value, text):
    assert format_inr(value) == text


def test_pdf_has_title_period_kpis_charts_and_summary(out):
    k = kpis()
    charts = charts_for_kpis(k)["paths"]
    result = build_mis_pdf(k, charts, summary="Sales were steady; C003 was the largest customer.")
    text = pdf_text(result["pdf_path"])
    assert text.startswith(b"%PDF")
    for expected in [b"Weekly MIS Report", b"2025-04-01 to 2025-06-30", b"INR 1,48,000.00", b"INR 36,500.00",
                     b"24.66%", b"INR 15,960.00", b"INR 86,760.00", b"48.2 days", b"C003 was the largest",
                     b"Synthetic data"]:
        assert expected in text, expected
    assert b"/Subtype /Image" in text and b"Chart not available" not in text
    assert result["missing_charts"] == []
    assert result["sha256"] == delivery_tool.file_sha256(result["pdf_path"])
    assert result["pdf_path"].startswith(str(out / "reports"))


def test_pdf_still_builds_when_a_chart_is_missing(out):
    result = build_mis_pdf(kpis(), [str(out / "no_such_chart.png")])
    text = pdf_text(result["pdf_path"])
    assert result["missing_charts"] == [str(out / "no_such_chart.png")]
    assert b"Chart not available" in text and b"/Subtype /Image" not in text


def test_pdf_without_charts_or_summary():
    text = pdf_text(build_mis_pdf(kpis())["pdf_path"])
    assert b"no charts were provided" in text
    assert b"No commentary was provided" in text


def test_pdf_shows_not_available_instead_of_a_number():
    text = pdf_text(build_mis_pdf(kpis())["pdf_path"])  # no input tax credit given
    assert b"Not available" in text and b"gst_payable" in text


def test_summary_text_cannot_break_the_layout():
    result = build_mis_pdf(kpis(), summary="Margin <b>up</b> & costs < 5% of sales")
    text = pdf_text(result["pdf_path"])
    assert b"(Margin <" in text  # the "<b>" is printed as text, not read as bold formatting


def test_bad_kpi_input_is_rejected():
    with pytest.raises(ReportInputError):
        build_mis_pdf({"revenue": "1"})


def test_generate_mis_pdf_tool_on_real_data():
    result = json.loads(generate_mis_pdf.invoke({"period_start": "2025-04-01", "period_end": "2025-04-07",
                                                 "summary": "First week of April."}))
    if "error" in result:
        pytest.skip(result["error"])
    assert os.path.isfile(result["pdf_path"]) and len(result["sha256"]) == 64


# ================================================================ send_report and approval

@pytest.fixture
def pdf(out):
    return build_mis_pdf(kpis(), out_path=out / "reports" / "weekly.pdf")["pdf_path"]


def deliveries(out) -> list[dict]:
    path = out / "deliveries.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_no_approval_means_not_sent(out, pdf):
    result = deliver_report(pdf, "owner@demo.example.com", None)
    assert result["status"] == "not_sent" and "approve" in result["reason"]
    assert deliveries(out) == []


def test_pending_approval_means_not_sent(out, pdf):
    token = request_approval(pdf)["token"]
    result = deliver_report(pdf, "owner@demo.example.com", token)
    assert result["status"] == "not_sent" and "pending" in result["reason"]
    assert deliveries(out) == []


def test_rejected_report_is_not_sent(out, pdf):
    token = request_approval(pdf)["token"]
    record_decision(token, "rejected", "Accountant", "Fix the summary")
    result = deliver_report(pdf, "owner@demo.example.com", token)
    assert result["status"] == "not_sent" and "rejected" in result["reason"]
    assert deliveries(out) == []


def test_approved_report_is_sent_once_and_recorded(out, pdf):
    token = request_approval(pdf)["token"]
    record_decision(token, "approved", "Accountant")
    result = deliver_report(pdf, "owner@demo.example.com", token)
    assert result["status"] == "simulated_sent" and "Simulation only" in result["note"]
    log = deliveries(out)
    assert len(log) == 1
    assert log[0]["recipient"] == "owner@demo.example.com"
    assert log[0]["report_path"] == os.path.realpath(pdf) or log[0]["report_path"].endswith("weekly.pdf")
    assert log[0]["approved_by"] == "Accountant" and log[0]["channel"] == "simulated"
    again = deliver_report(pdf, "owner@demo.example.com", token)
    assert again["status"] == "not_sent" and "already used" in again["reason"]
    assert len(deliveries(out)) == 1


def test_made_up_token_is_refused(out, pdf):
    for token in ["approved", "yes", "x" * 22]:
        assert deliver_report(pdf, "owner@demo.example.com", token)["status"] == "not_sent"
    assert deliveries(out) == []


def test_pdf_changed_after_approval_is_refused(out, pdf):
    token = request_approval(pdf)["token"]
    record_decision(token, "approved", "Accountant")
    with open(pdf, "ab") as f:
        f.write(b"% edited after approval")
    result = deliver_report(pdf, "owner@demo.example.com", token)
    assert result["status"] == "not_sent" and "changed after" in result["reason"]


def test_approval_for_another_report_is_refused(out, pdf):
    other = build_mis_pdf(kpis(), out_path=out / "reports" / "other.pdf")["pdf_path"]
    token = request_approval(other)["token"]
    record_decision(token, "approved", "Accountant")
    assert "different report" in deliver_report(pdf, "owner@demo.example.com", token)["reason"]


@pytest.mark.parametrize("recipient", ["", "not-an-email", "9876543210", "owner@"])
def test_bad_recipient_is_refused_even_when_approved(pdf, recipient):
    token = request_approval(pdf)["token"]
    record_decision(token, "approved", "Accountant")
    assert deliver_report(pdf, recipient, token)["status"] == "not_sent"


def test_whatsapp_number_recipient_is_accepted(pdf):
    token = request_approval(pdf)["token"]
    record_decision(token, "approved", "Accountant")
    assert deliver_report(pdf, "+919000000001", token)["status"] == "simulated_sent"


def test_decision_rules(pdf):
    token = request_approval(pdf)["token"]
    with pytest.raises(ValueError):
        record_decision(token, "maybe", "Accountant")
    with pytest.raises(ValueError):
        record_decision(token, "approved", "  ")
    record_decision(token, "approved", "Accountant")
    with pytest.raises(ValueError):
        record_decision(token, "rejected", "Accountant")  # decided already
    with pytest.raises(KeyError):
        record_decision("unknown", "approved", "Accountant")


def test_nothing_really_leaves_the_machine_and_no_secrets_shown(pdf, monkeypatch):
    import smtplib
    import socket

    def boom(*a, **k):
        raise AssertionError("tried to use the network")

    monkeypatch.setattr(smtplib, "SMTP", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-real-key")
    token = request_approval(pdf)["token"]
    record_decision(token, "approved", "Accountant")
    out_json = send_report.invoke({"pdf_path": pdf, "recipient": "owner@demo.example.com", "approval_token": token})
    assert json.loads(out_json)["status"] == "simulated_sent"
    assert "sk-test-not-a-real-key" not in out_json


def test_llm_cannot_approve_through_the_tool(out, pdf):
    """The tool has no way to approve: a guessed token does nothing, and approval functions aren't tools."""
    out_json = send_report.invoke({"pdf_path": pdf, "recipient": "owner@demo.example.com", "approval_token": "approved"})
    assert json.loads(out_json)["status"] == "not_sent"
    tool_names = {t.name for t in TOOLS}
    assert "send_report" in NEEDS_APPROVAL
    assert not {"request_approval", "record_decision"} & tool_names


# ================================================================ the whole weekly pipeline

def test_weekly_pipeline_kpis_charts_pdf_approval_send(out):
    k = kpis()
    charts = charts_for_kpis(k)["paths"]
    report = build_mis_pdf(k, charts, summary="Revenue was INR 1,48,000.00 at a 24.66% gross margin.")
    approval = request_approval(report["pdf_path"])
    assert approval["sha256"] == report["sha256"]
    assert deliver_report(report["pdf_path"], "owner@demo.example.com", approval["token"])["status"] == "not_sent"
    record_decision(approval["token"], "approved", "Accountant")
    sent = deliver_report(report["pdf_path"], "owner@demo.example.com", approval["token"])
    assert sent["status"] == "simulated_sent"
    assert deliveries(out)[0]["sha256"] == report["sha256"]
