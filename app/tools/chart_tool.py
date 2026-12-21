"""make_chart: draws the MIS charts with Matplotlib (Day 7).

It only plots numbers that compute_kpis already calculated; it never adds anything up.
Two charts:
  sales_trend    line chart of revenue by invoice date  (kpis["sales_trend"])
  top_customers  bar chart of revenue by customer        (kpis["top_customers"])
Charts are saved as PNG files in outputs/charts/ (ignored by git). Empty data gives no file and a
reason, never an empty or made-up chart.
"""
import hashlib
import json
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")  # draw to files only: no window, works on servers and in tests
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402
from langchain_core.tools import tool  # noqa: E402

OUTPUT_DIR = Path(__file__).resolve().parents[2] / "outputs" / "charts"
CHART_KINDS = ("sales_trend", "top_customers")
COLOR = "#2a6fb0"


class ChartInputError(ValueError):
    """The chart data is unusable. Message is safe to show."""


def _rupees(value: float, _pos=None) -> str:
    """Axis labels in Indian style: 1.5 L for lakh, 2.3 Cr for crore."""
    if abs(value) >= 1e7:
        return f"{value / 1e7:.1f} Cr"
    if abs(value) >= 1e5:
        return f"{value / 1e5:.1f} L"
    return f"{value:,.0f}"


def _points(data: Any, label_key: str) -> list[tuple[str, float]]:
    if not isinstance(data, list):
        raise ChartInputError("Chart data must be a list of rows.")
    points = []
    for row in data:
        if not isinstance(row, dict) or label_key not in row or "revenue" not in row:
            raise ChartInputError(f"Each row needs '{label_key}' and 'revenue'.")
        if row["revenue"] is None:
            continue  # not available: leave it out rather than plot it as 0
        try:
            points.append((str(row[label_key]), float(str(row["revenue"]))))  # float only for drawing
        except ValueError:
            raise ChartInputError(f"Revenue for {row[label_key]} is not a number.") from None
    return points


def _file_name(kind: str, points: list) -> str:
    digest = hashlib.sha256(json.dumps(points).encode()).hexdigest()[:10]
    return f"{kind}_{digest}.png"  # same data -> same file name


def draw_chart(kind: str, data: list[dict], title: str | None = None,
               out_dir: Path | str | None = None) -> dict[str, Any]:
    """Draw one chart. Returns {"path": "<png>"} or {"path": None, "reason": "..."}."""
    if kind not in CHART_KINDS:
        raise ChartInputError(f"Unknown chart kind {kind!r}. Use one of: {', '.join(CHART_KINDS)}.")
    label_key = "date" if kind == "sales_trend" else "customer_id"
    points = _points(data, label_key)
    if not points:
        return {"path": None, "reason": f"No data for the {kind.replace('_', ' ')} chart."}

    out_dir = Path(out_dir or OUTPUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / _file_name(kind, points)
    labels, values = zip(*points)

    fig, ax = plt.subplots(figsize=(8, 4), dpi=120)
    try:
        if kind == "sales_trend":
            ax.plot(labels, values, marker="o", color=COLOR, linewidth=2)
            ax.set_xlabel("Invoice date")
            ax.set_title(title or "Sales trend (revenue before GST)")
            step = max(1, len(labels) // 8)  # at most ~8 date labels so they stay readable
            ax.set_xticks(range(0, len(labels), step))
            ax.set_xticklabels(labels[::step], rotation=30, ha="right")
        else:
            bars = ax.barh(labels[::-1], values[::-1], color=COLOR)  # largest at the top
            ax.set_xlabel("Revenue (INR, before GST)")
            ax.set_title(title or "Top customers by revenue")
            ax.bar_label(bars, labels=[_rupees(v) for v in values[::-1]], padding=3, fontsize=8)
        value_axis = ax.yaxis if kind == "sales_trend" else ax.xaxis
        value_axis.set_major_formatter(FuncFormatter(_rupees))
        if kind == "sales_trend":
            ax.set_ylabel("Revenue (INR)")
        ax.grid(alpha=0.3)
        fig.tight_layout()
        fig.savefig(path)
    finally:
        plt.close(fig)  # free memory even if drawing failed
    return {"path": str(path)}


def charts_for_kpis(kpis: dict[str, Any], out_dir: Path | str | None = None) -> dict[str, Any]:
    """Draw both MIS charts from compute_kpis output. Returns {"paths": [...], "skipped": {kind: reason}}."""
    paths, skipped = [], {}
    for kind in CHART_KINDS:
        result = draw_chart(kind, kpis.get(kind) or [], out_dir=out_dir)
        if result["path"]:
            paths.append(result["path"])
        else:
            skipped[kind] = result["reason"]
    return {"paths": paths, "skipped": skipped}


@tool
def make_chart(period_start: str, period_end: str) -> str:
    """Draw the MIS charts (sales trend and top customers by revenue) for invoices dated
    period_start..period_end (YYYY-MM-DD). The numbers come from compute_kpis, not from you.
    Returns JSON with the saved PNG paths, and the reason for any chart that had no data.
    """
    from app.tools.kpi_tool import KPIInputError, kpis_for_period

    try:
        return json.dumps(charts_for_kpis(kpis_for_period(period_start, period_end)))
    except (KPIInputError, ChartInputError) as e:
        return json.dumps({"error": str(e)})
