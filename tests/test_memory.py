"""Day 10: conversation memory (MemorySaver + thread_id), follow-up questions, commentary with a
mocked LLM, and approval kept per thread. No paid API calls; outputs go to tmp_path."""
from datetime import date

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver

import app.api as api
from app.graph import build_graph, is_waiting_for_approval, resume_approval
from app.llm import OfflineLLM
from app.planning import plan_follow_up
from app.schemas import Commentary
from app.tools import chart_tool, delivery_tool, report_tool

TOP5_MARGIN = "Show me the top 5 customers by gross margin."
REPORT_DATE = date(2025, 12, 20)


@pytest.fixture(autouse=True)
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(chart_tool, "OUTPUT_DIR", tmp_path / "charts")
    monkeypatch.setattr(report_tool, "OUTPUT_DIR", tmp_path / "reports")
    monkeypatch.setattr(delivery_tool, "OUTPUT_DIR", tmp_path)
    monkeypatch.delenv("MIS_REPORT_DATE", raising=False)
    return tmp_path


@pytest.fixture
def graph():
    return build_graph(OfflineLLM())


class FakeLLM:
    """.with_structured_output() stand-in: returns prepared outputs in order, then refuses."""

    def __init__(self, *outputs):
        self.outputs = list(outputs)

    def with_structured_output(self, _schema):
        return self

    def invoke(self, _messages):
        if not self.outputs:
            raise ValueError("no more prepared outputs")
        return self.outputs.pop(0)


def cfg(thread):
    return {"configurable": {"thread_id": thread}}


def ask(graph, thread, text):
    return graph.invoke({"messages": [HumanMessage(content=text)]}, cfg(thread))


def reply(out):
    return out["messages"][-1].content


def top(out):
    return [(c["customer_id"], c["gross_margin"], c["revenue"]) for c in out["kpi_data"]["top_customers"]]


# ---------------------------------------------------------------- the checkpointer

def test_graph_compiles_with_memory_saver(graph):
    assert isinstance(graph.checkpointer, MemorySaver)


def test_a_given_checkpointer_is_used():
    saver = MemorySaver()
    assert build_graph(OfflineLLM(), checkpointer=saver).checkpointer is saver


def test_history_is_kept_in_the_same_thread(graph):
    ask(graph, "t", TOP5_MARGIN)
    out = ask(graph, "t", "how are we doing")
    humans = [m.content for m in out["messages"] if isinstance(m, HumanMessage)]
    assert humans == [TOP5_MARGIN, "how are we doing"]
    assert any("Top 5 customers by gross margin" in str(m.content) for m in out["messages"])


def test_separate_threads_have_separate_histories(graph):
    ask(graph, "one", TOP5_MARGIN)
    out = ask(graph, "two", "how are we doing")
    assert [m.content for m in out["messages"] if isinstance(m, HumanMessage)] == ["how are we doing"]
    assert graph.get_state(cfg("two")).values.get("last_plan") is None
    assert graph.get_state(cfg("one")).values["last_plan"]["rank_by"] == "gross_margin"


# ---------------------------------------------------------------- follow-up questions use the thread's context

def test_follow_up_changes_only_the_period(graph):
    ask(graph, "f", TOP5_MARGIN)
    out = ask(graph, "f", "What about last month?")
    plan = out["query_plan"]
    assert (plan["intent"], plan["rank_by"], plan["top_n"]) == ("top_customers", "gross_margin", 5)
    assert (plan["period"]["start"], plan["period"]["end"]) == ("2025-11-01", "2025-11-30")
    assert reply(out).startswith("Following up on your previous question.")
    assert "Top 5 customers by gross margin, November 2025" in reply(out)
    # Same figures as asking the full question in a fresh thread: the follow-up is not guessed.
    full = ask(graph, "full", "top 5 customers by gross margin last month")
    assert top(out) == top(full)


def test_follow_up_can_change_the_ranking_and_count(graph):
    ask(graph, "r", TOP5_MARGIN)
    by_revenue = ask(graph, "r", "and by revenue?")
    assert by_revenue["query_plan"]["rank_by"] == "revenue"
    assert by_revenue["query_plan"]["period"]["start"] == "2025-01-01"  # period kept
    revenues = [float(r) for _, _, r in top(by_revenue)]
    assert revenues == sorted(revenues, reverse=True)
    top3 = ask(graph, "r", "top 3?")
    assert len(top(top3)) == 3 and top3["query_plan"]["rank_by"] == "revenue"


def test_follow_up_can_switch_to_the_kpi_summary(graph):
    ask(graph, "k", TOP5_MARGIN)
    ask(graph, "k", "what about last month?")
    out = ask(graph, "k", "and GST?")
    assert out["query_plan"]["intent"] == "kpi_summary"
    assert out["query_plan"]["period"]["start"] == "2025-11-01"  # from the previous turn
    assert "Output GST" in reply(out)


def test_follow_up_without_context_asks_instead_of_guessing(graph):
    out = ask(graph, "fresh", "What about last month?")
    assert out["task_type"] == "CLARIFICATION" and out.get("kpi_data") is None


def test_follow_up_cannot_get_around_a_refusal(graph):
    ask(graph, "x", TOP5_MARGIN)
    out = ask(graph, "x", "and expenses last month?")
    assert out["task_type"] == "ERROR" and out.get("kpi_data") is None


def test_follow_up_never_pauses_for_approval(graph, out):
    ask(graph, "p", TOP5_MARGIN)
    result = ask(graph, "p", "what about last month?")
    assert result["approval_status"] == "not_required" and result.get("pending_action") is None
    assert not is_waiting_for_approval(graph, cfg("p"))


def test_mis_report_is_not_followed_up(graph):
    ask(graph, "m", "Prepare the weekly MIS report")
    resume_approval(graph, cfg("m"), False)
    out = ask(graph, "m", "what about last month?")
    assert out["task_type"] == "CLARIFICATION"  # only answered questions become context


@pytest.mark.parametrize("text", ["Which customer had the highest sales in the first quarter of the year?",
                                  "and?", "thanks"])
def test_not_a_follow_up(text):
    previous = {"kind": "kpi", "intent": "top_customers", "period": {"start": "2025-01-01", "end": "2025-12-20",
                "label": "x"}, "top_n": 5, "rank_by": "gross_margin"}
    assert plan_follow_up(text, previous, REPORT_DATE) is None


def test_no_previous_plan_means_no_follow_up():
    assert plan_follow_up("what about last month?", None, REPORT_DATE) is None


# ---------------------------------------------------------------- commentary with a mocked LLM

def test_commentary_from_the_llm_is_used_when_it_passes_the_checks():
    good = Commentary(summary="Sales held up through the month.",
                      missing_information=["GST payable: input tax credit is not in the data."])
    out = ask(build_graph(FakeLLM(good)), "c1", "What was revenue last month?")
    assert out["commentary"]["summary"] == "Sales held up through the month."
    assert "Sales held up through the month." in reply(out)
    assert "Key figures for November 2025" in reply(out)  # figures still written by code


def test_commentary_with_an_invented_number_is_replaced_by_the_template():
    made_up = Commentary(summary="Sales were INR 99,99,999 this month.",
                         missing_information=["GST payable: input tax credit is not in the data."])
    out = ask(build_graph(FakeLLM(made_up, made_up)), "c2", "What was revenue last month?")
    assert "99,99,999" not in reply(out)
    assert out["commentary"]["summary"].startswith("For 2025-11-01 to 2025-11-30")


# ---------------------------------------------------------------- approval is kept per thread

def test_approving_another_thread_does_not_send(graph, out):
    ask(graph, "report", "Prepare the weekly MIS report")
    other = resume_approval(graph, cfg("someone-else"), True)  # nothing paused there
    assert other.get("delivery") is None
    assert is_waiting_for_approval(graph, cfg("report"))
    assert not (out / "deliveries.jsonl").exists()


def test_history_survives_the_approval_pause(graph):
    ask(graph, "h", TOP5_MARGIN)
    ask(graph, "h", "Prepare the weekly MIS report")
    done = resume_approval(graph, cfg("h"), True)
    humans = [m.content for m in done["messages"] if isinstance(m, HumanMessage)]
    assert humans == [TOP5_MARGIN, "Prepare the weekly MIS report"]
    assert done["delivery"]["status"] == "simulated_sent"
    assert done["last_plan"]["rank_by"] == "gross_margin"  # earlier context kept


# ---------------------------------------------------------------- the API keeps memory per thread_id

def test_api_follow_up_uses_the_same_thread(monkeypatch):
    monkeypatch.setattr(api, "graph", build_graph(OfflineLLM()))
    client = TestClient(api.app)
    client.post("/chat", json={"thread_id": "api-mem", "message": TOP5_MARGIN})
    r = client.post("/chat", json={"thread_id": "api-mem", "message": "What about last month?"}).json()
    assert "Top 5 customers by gross margin, November 2025" in r["reply"]
    r = client.post("/chat", json={"thread_id": "api-other", "message": "What about last month?"}).json()
    assert r["reply"].endswith("?") and "Top 5" not in r["reply"]
