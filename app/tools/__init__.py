"""Your agent's tools (Days 6-7). Add each new tool to TOOLS."""
from app.tools.example_tool import lookup_record, send_message
from app.tools.sql_tool import run_sql

TOOLS = [lookup_record, send_message, run_sql]

# Tools that change something in the real world need a human "yes" first (Day 11).
NEEDS_APPROVAL = {"send_message"}
