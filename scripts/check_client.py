"""Day 17 onboarding check: is a client profile and its data ready for the agent?

    python scripts/check_client.py                          # the active profile (config/client.yaml)
    python scripts/check_client.py config/client_beta.yaml

Reads the profile and the books (read-only), then prints what the agent will see: the business, the
report settings, how many customers, invoices and payments were imported, the dates covered, what had
to be skipped and which ledgers are not mapped yet, and the key figures for the latest month. Nothing
is sent and nothing is written. Exit code 1 if the profile or data can't be used.
"""
from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.client import CONFIG_ENV, ClientConfigError, coverage_text, load_books, load_client  # noqa: E402


def main() -> int:
    if len(sys.argv) > 1:
        os.environ[CONFIG_ENV] = sys.argv[1]
    try:
        config = load_client()
        books = load_books(config)
    except ClientConfigError as e:
        print(f"NOT READY: {e}")
        return 1

    t = books.tables
    print(f"Client:      {config.company_name} ({config.client_id})")
    print(f"Report:      {config.report_title}, FY starts {date(2000, config.fy_start_month, 1):%B}, "
          f"for {config.reporting.recipient_name or '(recipient_name not set)'}")
    print(f"Sent to:     {config.report_recipient or 'NOT SET (report_recipient)'} after approval by "
          f"{config.reporting.approval_email or '(approval_email not set)'}")
    print(f"Data:        {config.data.source} in {config.data.path}")
    print(f"Imported:    {len(t['customers'])} customers, {len(t['invoices'])} invoices, "
          f"{len(t['invoice_items'])} sales lines, {len(t['payments'])} payments")
    print(f"Covers:      {coverage_text(t)}")

    print(f"Skipped:     {len(books.skipped)}")
    for s in books.skipped[:10]:
        print(f"  - {s.get('file', '')} {s['voucher']}: {s['reason']}")
    print(f"Warnings:    {len(books.warnings)}")
    for w in books.warnings[:10]:
        print(f"  - {w}")

    problems = []
    if not config.report_recipient:
        problems.append("report_recipient is not set, so no report can be sent")
    if not any(r.get("status") not in ("Draft", "Cancelled") for r in t["invoices"]):
        problems.append("no live sales invoices were imported")
    if problems:
        print("NOT READY: " + "; ".join(problems))
        return 1

    from app.planning import default_report_date, resolve_period
    from app.tools.kpi_tool import kpis_for_period
    from app.tools.report_tool import format_inr

    period = resolve_period("this month", default_report_date())
    kpis = kpis_for_period(period["start"], period["end"])
    print(f"Latest month ({period['label']}): {kpis['invoice_count']} invoices, sales (before GST) "
          f"{format_inr(kpis['revenue'])}, output GST {format_inr(kpis['gst']['output_total'])}")
    print("READY" + (" (check the warnings above)" if books.warnings or books.skipped else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
