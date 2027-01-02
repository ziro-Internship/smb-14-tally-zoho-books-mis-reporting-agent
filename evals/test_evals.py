"""Day 18: run the 30 eval conversations with pytest.

    pytest evals/            # one test per case, plus "the books never change"
    python evals/run_evals.py   # the same cases, with the pass rate, metrics and evals/report.md

Both use evals/conversations.yaml and the same checks (run_evals.check / run_case). This one always
uses the offline model, so it is deterministic and never makes a paid LLM call, even if .env sets
LLM_MODEL; it never sends traces either.
"""
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "evals"))

import run_evals  # noqa: E402
from app import tracing  # noqa: E402
from app.graph import build_graph  # noqa: E402
from app.llm import OfflineLLM  # noqa: E402
from app.tools import chart_tool, delivery_tool, report_tool  # noqa: E402
from app.tools.sql_tool import execute_sql  # noqa: E402

CASES = yaml.safe_load((ROOT / "evals" / "conversations.yaml").read_text(encoding="utf-8"))
BOOKS = "SELECT COUNT(*) AS n, SUM(total_amount) AS t FROM invoices"


@pytest.fixture(autouse=True)
def _offline_and_private(tmp_path, monkeypatch):
    monkeypatch.setenv("MIS_TRACING", "off")                 # never send traces from a test run
    monkeypatch.delenv("MIS_CLIENT_CONFIG", raising=False)    # the evals are written for the default client
    monkeypatch.delenv("MIS_REPORT_DATE", raising=False)
    monkeypatch.setattr(chart_tool, "OUTPUT_DIR", tmp_path / "charts")
    monkeypatch.setattr(report_tool, "OUTPUT_DIR", tmp_path / "reports")
    monkeypatch.setattr(delivery_tool, "OUTPUT_DIR", tmp_path)
    tracing.reset()
    yield
    tracing.reset()


@pytest.fixture(scope="module")
def graph():
    return build_graph(OfflineLLM())


def test_case_ids_are_unique():
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids)) == 30


@pytest.mark.parametrize("case", CASES, ids=[f"{c['id']}-{c.get('category', '-')}" for c in CASES])
def test_eval_case(case, graph):
    problems, facts = run_evals.run_case(case, graph, run_evals.UsageCounter())
    assert not facts["crashed"], problems
    assert problems == []


def test_the_books_never_change(graph):
    before = execute_sql(BOOKS)["rows"]
    for case in CASES:
        run_evals.run_case(case, graph, run_evals.UsageCounter())
    assert execute_sql(BOOKS)["rows"] == before
