"""generate_mis_pdf: lays out the weekly MIS report as a PDF with ReportLab (Day 7).

It formats numbers that compute_kpis already calculated; it never calculates them.
The PDF has: title, client, reporting period, KPI table, top customers, charts, summary,
notes on anything not available, and a synthetic-data footer. A missing chart is listed in
the report instead of breaking it. PDFs are saved in outputs/reports/ (ignored by git).

The accountant must approve the PDF before send_report will send it (DESIGN.md section 10).
"""
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from langchain_core.tools import tool
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

OUTPUT_DIR = Path(__file__).resolve().parents[2] / "outputs" / "reports"
NOT_AVAILABLE = "Not available"
REQUIRED_KEYS = ("period", "revenue", "cogs", "gross_margin", "gross_margin_pct", "gst", "receivables", "dso_days")


class ReportInputError(ValueError):
    """The KPI input is unusable. Message is safe to show."""


def format_inr(value: Any) -> str:
    """Rupees with Indian digit grouping: 1234567.5 -> 'INR 12,34,567.50'."""
    if value is None:
        return NOT_AVAILABLE
    amount = Decimal(str(value)).quantize(Decimal("0.01"))
    sign = "-" if amount < 0 else ""
    whole, paise = f"{abs(amount):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        whole = ",".join([head, *groups, tail]) if head else ",".join([*groups, tail])
    return f"{sign}INR {whole}.{paise}"


def _pct(value: Any) -> str:
    return NOT_AVAILABLE if value is None else f"{Decimal(str(value)):.2f}%"


def _days(value: Any) -> str:
    return NOT_AVAILABLE if value is None else f"{Decimal(str(value)):.1f} days"


def _table(rows: list[list[str]], widths: list[float]) -> Table:
    table = Table(rows, colWidths=widths, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2a6fb0")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f2f6fa")]),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#c8d3de")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def build_mis_pdf(kpis: dict[str, Any], chart_paths: list[str] | None = None, summary: str | None = None,
                  out_path: Path | str | None = None, client_name: str = "Demo Client",
                  prepared_for: str | None = None, client_id: str | None = None,
                  title: str = "Weekly MIS Report") -> dict[str, Any]:
    """Write the MIS PDF. kpis: compute_kpis output (Decimals or strings).

    Returns {"pdf_path", "sha256", "missing_charts"}. Charts that don't exist are listed in the PDF
    and in "missing_charts"; they don't stop the report.
    """
    if not isinstance(kpis, dict) or any(k not in kpis for k in REQUIRED_KEYS):
        raise ReportInputError(f"KPI results must include: {', '.join(REQUIRED_KEYS)}.")
    period = kpis["period"]
    start, end, as_of = (str(period.get(k)) for k in ("start", "end", "as_of"))
    if out_path is None:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        prefix = f"mis_{client_id}_" if client_id else "mis_"   # Day 17: clients never share a file
        out_path = OUTPUT_DIR / f"{prefix}{start}_{end}.pdf"
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    styles = getSampleStyleSheet()
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=8, textColor=colors.HexColor("#555555"))
    story = [
        Paragraph(escape(title), styles["Title"]),
        Paragraph(f"<b>{escape(client_name)}</b> &nbsp;|&nbsp; Reporting period: {escape(start)} to {escape(end)}"
                  f" &nbsp;|&nbsp; Receivables as of {escape(as_of)}", styles["Normal"]),
        Paragraph((f"For {escape(prepared_for)}. " if prepared_for else "")
                  + "Prepared for accountant review. Not to be sent before approval.", small),
        Spacer(1, 0.4 * cm),
        Paragraph("Key figures", styles["Heading2"]),
    ]

    gst = kpis.get("gst") or {}
    kpi_rows = [
        ["KPI", "Value"],
        ["Sales / revenue (before GST)", format_inr(kpis["revenue"])],
        ["Cost of goods sold (COGS)", format_inr(kpis["cogs"])],
        ["Gross margin", format_inr(kpis["gross_margin"])],
        ["Gross margin %", _pct(kpis["gross_margin_pct"])],
        ["Output GST (CGST + SGST + IGST)", format_inr(gst.get("output_total"))],
        ["   CGST / SGST / IGST", " / ".join(format_inr(gst.get(k)) for k in ("cgst", "sgst", "igst"))
         if gst else NOT_AVAILABLE],
        ["GST payable (after input tax credit)", format_inr(kpis.get("gst_payable"))],
        ["Receivables outstanding", format_inr(kpis["receivables"])],
        ["DSO (days sales outstanding)", _days(kpis["dso_days"])],
        ["Invoices in period", str(kpis.get("invoice_count", NOT_AVAILABLE))],
    ]
    story.append(_table(kpi_rows, [8 * cm, 8.5 * cm]))

    top = kpis.get("top_customers") or []
    if top:
        story += [Spacer(1, 0.4 * cm), Paragraph("Top customers by revenue", styles["Heading2"])]
        rows = [["Customer", "Revenue", "Gross margin", "Margin %"]]
        rows += [[str(c["customer_id"]), format_inr(c["revenue"]), format_inr(c.get("gross_margin")),
                  _pct(c.get("gross_margin_pct"))] for c in top]
        story.append(_table(rows, [3.5 * cm, 4.5 * cm, 4.5 * cm, 3 * cm]))

    story += [Spacer(1, 0.4 * cm), Paragraph("Charts", styles["Heading2"])]
    missing = []
    for p in chart_paths or []:
        if p and Path(p).is_file():
            story += [Image(str(p), width=16 * cm, height=8 * cm), Spacer(1, 0.2 * cm)]
        else:
            missing.append(str(p))
    if missing or not chart_paths:
        story.append(Paragraph("Chart not available: " + (", ".join(escape(Path(m).name) for m in missing)
                                                          if missing else "no charts were provided."), small))

    story += [Spacer(1, 0.4 * cm), Paragraph("Summary", styles["Heading2"]),
              Paragraph(escape(summary) if summary and summary.strip()
                        else "No commentary was provided. The figures above are the full report.", styles["Normal"])]

    notes = kpis.get("not_available") or {}
    if notes:
        story += [Spacer(1, 0.3 * cm), Paragraph("Not available", styles["Heading3"])]
        story += [Paragraph(f"<b>{escape(k)}</b>: {escape(str(v))}", small) for k, v in notes.items()]

    story += [Spacer(1, 0.5 * cm),
              Paragraph("All figures are calculated by Python tools from the accounting data; the AI only writes the "
                        "summary. Synthetic data generated for the Ziro.digital internship: not real accounting "
                        "records.", small)]

    SimpleDocTemplate(str(out_path), pagesize=A4, title=title, author=client_name,
                      leftMargin=2 * cm, rightMargin=2 * cm, topMargin=1.5 * cm, bottomMargin=1.5 * cm).build(story)
    sha = hashlib.sha256(out_path.read_bytes()).hexdigest()
    return {"pdf_path": str(out_path), "sha256": sha, "missing_charts": missing}


@tool
def generate_mis_pdf(period_start: str, period_end: str, summary: str = "") -> str:
    """Build the weekly MIS report PDF for invoices dated period_start..period_end (YYYY-MM-DD).

    KPIs and charts are calculated by compute_kpis and make_chart inside this tool, so every number
    in the PDF comes from the data. `summary` is your short plain-English commentary: use only
    numbers that compute_kpis returned. Returns JSON with pdf_path and sha256. The PDF still needs
    the accountant's approval before send_report can send it.
    """
    from app.tools.chart_tool import ChartInputError, charts_for_kpis
    from app.tools.kpi_tool import KPIInputError, kpis_for_period

    try:
        kpis = kpis_for_period(period_start, period_end)
        charts = charts_for_kpis(kpis)
        return json.dumps(build_mis_pdf(kpis, charts["paths"], summary))
    except (KPIInputError, ChartInputError, ReportInputError) as e:
        return json.dumps({"error": str(e)})

