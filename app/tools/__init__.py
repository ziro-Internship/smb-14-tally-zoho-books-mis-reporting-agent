"""Your agent's tools (Days 6-7). Add each new tool to TOOLS."""
from app.tools.example_tool import lookup_record, send_message
from app.tools.sql_tool import run_sql
from app.tools.kpi_tool import compute_kpis
from app.tools.chart_tool import make_chart
from app.tools.report_tool import generate_mis_pdf
from app.tools.delivery_tool import send_report

TOOLS = [lookup_record, send_message, run_sql, compute_kpis, make_chart, generate_mis_pdf, send_report]

# Tools that change something in the real world need a human "yes" first (Day 11).
NEEDS_APPROVAL = {"send_message", "send_report"}
