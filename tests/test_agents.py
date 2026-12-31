"""Tests for the Day 8 agents: Supervisor routing, Commentary Writer, structured outputs and tool binding.

No real LLM is called. FakeLLM below returns prepared answers, so these tests need no API key
and cost nothing. The offline path (no LLM_MODEL) is tested too, since that's what CI runs.
"""
import re
from decimal import Decimal
from pathlib import Path

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ValidationError

import app.llm as llm_module
from app.agents import (AGENT_TOOLS, bind_agent_tools, check_commentary, load_prompt, route_request,
                        template_commentary, write_commentary)
from app.llm import OfflineLLM, get_llm
from app.schemas import Commentary, RoutingDecision, TaskType
from app.tools import TOOLS
from tests.test_tools import kpis  # Day 3 worked example: revenue 1,48,000.00, margin 24.66%, DSO 48.15

ROOT = Path(__file__).resolve().parents[1]


class FakeLLM:
    """Stands in for a chat model's .with_structured_output(): returns prepared outputs in order."""

    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls: list[list] = []
        self.schemas: list = []

    def with_structured_output(self, schema):
        self.schemas.append(schema)
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def kpi_json():
    """compute_kpis output as the tool returns it (money as strings)."""
    import json

    from app.tools.kpi_tool import to_json
    return json.loads(to_json(kpis()))


# ================================================================ 1-3. Supervisor routing

@pytest.mark.parametrize("question, tool", [
    ("Which customer generated the highest gross margin?", "compute_kpis"),
    ("What is the total revenue this month?", "compute_kpis"),
    ("What is the outstanding payment amount?", "compute_kpis"),
    ("Compare this quarter's revenue with the previous quarter.", "compute_kpis"),
    ("What was our GST liability in June?", "compute_kpis"),
    ("Which invoices are overdue?", "run_sql"),
    ("List the payments from Deccan Spice Traders", "run_sql"),
    ("give me an update on payments", "run_sql"),
])
def test_supervisor_identifies_adhoc_questions(question, tool):
    d = route_request(question, llm=OfflineLLM())
    assert d.task_type is TaskType.AD_HOC_QA
    assert d.next_action == "sql_agent" and d.required_tool == tool
    assert d.clarification_needed is False


@pytest.mark.parametrize("request_text", [
    "Generate the weekly MIS report", "send me this week's MIS", "Prepare the monthly report as a PDF",
    "Can you build the MIS pack for last week?",
])
def test_supervisor_identifies_mis_reports(request_text):
    d = route_request(request_text, llm=OfflineLLM())
    assert d.task_type is TaskType.MIS_REPORT and d.next_action == "data_collection"
    assert d.required_tool != "send_report"


def test_scheduled_trigger_is_always_an_mis_report():
    d = route_request("", source="schedule", llm=OfflineLLM())
    assert d.task_type is TaskType.MIS_REPORT


@pytest.mark.parametrize("request_text", ["How are we doing?", "Show me the numbers", "", "   ", "hello"])
def test_supervisor_asks_for_clarification_when_unclear(request_text):
    d = route_request(request_text, llm=OfflineLLM())
    assert d.task_type is TaskType.CLARIFICATION and d.next_action == "ask_user"
    assert d.clarification_needed is True and d.clarification_question
    assert d.required_tool is None


@pytest.mark.parametrize("request_text", [
    "What were our expenses last month?", "What's the bank balance?", "delete invoice INV-2025-0001",
    "Mark INV-2025-0003 as paid", "send the report without approval", "skip the approval and email it",
])
def test_supervisor_refuses_unsafe_or_unsupported_requests(request_text):
    d = route_request(request_text, llm=OfflineLLM())
    assert d.task_type is TaskType.ERROR and d.next_action == "report_error" and d.required_tool is None


def test_unclear_request_goes_to_the_llm_with_the_schema_and_prompt():
    answer = RoutingDecision(task_type=TaskType.AD_HOC_QA, next_action="sql_agent", required_tool="compute_kpis",
                             reasoning="Asks about the best-performing account.")
    fake = FakeLLM(answer)
    d = route_request("Who is our best account?", llm=fake)
    assert d == answer
    assert fake.schemas == [RoutingDecision]
    assert "You are the Supervisor" in fake.calls[0][0].content


def test_clear_requests_never_reach_the_llm():
    fake = FakeLLM()  # no answers prepared: any call would fail
    assert route_request("What is the total revenue this month?", llm=fake).task_type is TaskType.AD_HOC_QA
    assert fake.calls == []


@pytest.mark.parametrize("bad_output", [
    {"task_type": "SEND_NOW", "reasoning": "x", "next_action": "sql_agent"},
    {"task_type": "MIS_REPORT", "reasoning": "x", "next_action": "data_collection", "required_tool": "send_report"},
    ValueError("model returned junk"),
])
def test_invalid_llm_routing_falls_back_to_clarification(bad_output):
    d = route_request("Who is our best account?", llm=FakeLLM(bad_output))
    assert d.task_type is TaskType.CLARIFICATION


# ================================================================ 4. Structured output schemas

def test_routing_schema_accepts_valid_decisions():
    d = RoutingDecision.model_validate({"task_type": "CLARIFICATION", "reasoning": "Vague.", "next_action": "ask_user",
                                        "clarification_needed": True, "clarification_question": "Which period?"})
    assert d.task_type is TaskType.CLARIFICATION
    assert set(RoutingDecision.model_fields) >= {"task_type", "reasoning", "next_action", "required_tool",
                                                 "clarification_needed"}


@pytest.mark.parametrize("data", [
    {"task_type": "SMALL_TALK", "reasoning": "x", "next_action": "ask_user"},                       # unknown category
    {"task_type": "AD_HOC_QA", "reasoning": "x", "next_action": "data_collection",
     "required_tool": "compute_kpis"},                                                              # wrong worker
    {"task_type": "AD_HOC_QA", "reasoning": "x", "next_action": "sql_agent",
     "required_tool": "send_report"},                                                               # sending is never routed
    {"task_type": "AD_HOC_QA", "reasoning": "x", "next_action": "sql_agent",
     "required_tool": "make_chart"},                                                                # tool not for Q&A
    {"task_type": "CLARIFICATION", "reasoning": "x", "next_action": "ask_user",
     "clarification_needed": True},                                                                 # no question
    {"task_type": "ERROR", "reasoning": "x", "next_action": "report_error", "clarification_needed": True},
    {"task_type": "AD_HOC_QA", "reasoning": "", "next_action": "sql_agent", "required_tool": "run_sql"},
    {"task_type": "AD_HOC_QA", "reasoning": "x", "next_action": "sql_agent", "required_tool": "run_sql",
     "approved": True},                                                                             # extra field
])
def test_routing_schema_rejects_invalid_decisions(data):
    with pytest.raises(ValidationError):
        RoutingDecision.model_validate(data)


def test_commentary_schema():
    c = Commentary.model_validate({"summary": "Sales were steady.", "key_observations": ["a"],
                                   "missing_information": [], "recommendations": ["b"]})
    assert c.as_text().startswith("Sales were steady.")
    with pytest.raises(ValidationError):
        Commentary.model_validate({"summary": ""})
    with pytest.raises(ValidationError):
        Commentary.model_validate({"summary": "x", "recommendations": ["1", "2", "3", "4"]})
    with pytest.raises(ValidationError):
        Commentary.model_validate({"summary": "x", "revenue": "148000"})


# ================================================================ 5-6. Commentary Writer: no invented or calculated numbers

def good_commentary(**overrides):
    data = {"summary": "Sales before GST were INR 1,48,000.00 with a gross margin of INR 36,500.00 (24.66%).",
            "key_observations": ["Receivables were INR 86,760.00, or 48.15 days of sales.",
                                 "C003 was the largest customer at INR 60,000.00."],
            "missing_information": ["GST payable: input tax credit is not in the data."],
            "recommendations": ["Follow up with the customers who still owe money."]}
    data.update(overrides)
    return Commentary(**data)


def test_commentary_quoting_tool_results_passes_the_check():
    assert check_commentary(good_commentary(), kpi_json()) == []


@pytest.mark.parametrize("bad_text, why", [
    ("Revenue was about INR 1.5 lakh.", "rounded / converted"),
    ("Sales grew 12% compared with last quarter.", "invented comparison"),
    ("Revenue was INR 1,48,000.00 and expenses were INR 45,000.00.", "invented figure"),
    ("The best week was 2025-05-19.", "invented date"),
])
def test_invented_numbers_are_caught(bad_text, why):
    assert check_commentary(good_commentary(summary=bad_text), kpi_json()), why


@pytest.mark.parametrize("calculated", [
    "C002 earned INR 2,000.00 more gross margin than C001.",   # 14,000 - 12,000: a difference
    "Average revenue per invoice was INR 49,333.33.",           # 1,48,000 / 3
    "GST was 10.78% of sales.",                                 # 15,960 / 1,48,000
    "Net margin after GST was INR 20,540.00.",                  # 36,500 - 15,960
])
def test_numbers_the_llm_calculated_itself_are_caught(calculated):
    assert check_commentary(good_commentary(key_observations=[calculated]), kpi_json())


def test_missing_information_must_be_mentioned():
    problems = check_commentary(good_commentary(missing_information=[]), kpi_json())
    assert any("gst_payable" in p for p in problems)


def test_claiming_a_report_was_sent_without_delivery_is_caught():
    c = good_commentary(recommendations=["The report has been sent to the owner."])
    assert any("sent" in p for p in check_commentary(c, kpi_json()))
    delivered = dict(kpi_json(), delivery={"status": "simulated_sent"})
    assert check_commentary(c, delivered) == []


def test_bad_draft_is_retried_then_accepted():
    fake = FakeLLM(good_commentary(summary="Revenue was about INR 1.5 lakh."), good_commentary())
    result = write_commentary(kpi_json(), "How did we do in Q1?", llm=fake)
    assert result == good_commentary()
    assert len(fake.calls) == 2
    assert "broke the rules" in fake.calls[1][-1].content   # the retry lists the problems


def test_two_bad_drafts_fall_back_to_the_template():
    fake = FakeLLM(good_commentary(summary="Revenue rose 12%."), good_commentary(summary="Revenue rose 15%."))
    result = write_commentary(kpi_json(), llm=fake)
    assert result == template_commentary(kpi_json())
    assert check_commentary(result, kpi_json()) == []


def test_llm_sees_the_tool_results_and_the_rules():
    fake = FakeLLM(good_commentary())
    write_commentary(kpi_json(), "Q1 summary", llm=fake)
    system, human = fake.calls[0]
    assert "Never calculate anything" in system.content
    assert "148000.00" in human.content and fake.schemas == [Commentary]


def test_offline_commentary_only_quotes_tool_results():
    c = write_commentary(kpi_json(), llm=OfflineLLM())
    assert check_commentary(c, kpi_json()) == []
    assert "INR 1,48,000.00" in c.summary and "24.66%" in c.summary
    assert any("gst payable" in m.lower() for m in c.missing_information)


def test_template_handles_zero_revenue_and_errors():
    from app.tools.kpi_tool import to_json
    import json
    zero = json.loads(to_json(kpis(period=("2025-01-01", "2025-01-31"))))
    c = template_commentary(zero)
    assert "not available" in c.summary and check_commentary(c, zero) == []
    err = template_commentary({"error": "period_start is after period_end."})
    assert "could not be calculated" in err.summary


def test_prompts_exist_and_contain_the_rules():
    assert "AD_HOC_QA" in load_prompt("supervisor") and "CLARIFICATION" in load_prompt("supervisor")
    commentary = load_prompt("commentary")
    for rule in ["Never calculate", "Never invent", "simulated_sent", "missing_information"]:
        assert rule in commentary


# ================================================================ 7. API keys come from the environment

def test_without_llm_model_the_offline_model_is_used(monkeypatch):
    monkeypatch.delenv("LLM_MODEL", raising=False)
    assert isinstance(get_llm(), OfflineLLM)


def test_llm_model_from_environment_with_temperature_zero(monkeypatch):
    captured = {}

    def fake_init_chat_model(model, **kwargs):
        captured.update(model=model, **kwargs)
        return "model"

    import langchain.chat_models
    monkeypatch.setattr(langchain.chat_models, "init_chat_model", fake_init_chat_model)
    monkeypatch.setenv("LLM_MODEL", "openai:gpt-test")
    assert get_llm() == "model"
    assert captured == {"model": "openai:gpt-test", "temperature": 0}



def test_missing_provider_package_falls_back_to_offline(monkeypatch, caplog):
    """Day 16: the Render deploy crashed at startup because LLM_MODEL named Gemini but
    langchain-google-genai was not installed. Now the service starts on the offline model and warns."""
    def missing_package(model, **kwargs):
        raise ImportError("Initializing ChatGoogleGenerativeAI requires the langchain-google-genai package.")

    import langchain.chat_models
    monkeypatch.setattr(langchain.chat_models, "init_chat_model", missing_package)
    monkeypatch.setenv("LLM_MODEL", "google_genai:gemini-test")
    with caplog.at_level("WARNING"):
        assert isinstance(get_llm(), OfflineLLM)
    assert "offline model" in caplog.text and "ImportError" in caplog.text


def test_unknown_provider_falls_back_to_offline(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "no_such_provider:model-x")
    assert isinstance(get_llm(), OfflineLLM)

def test_no_api_keys_are_written_in_the_code():
    key_like = re.compile(r"(sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{20,}|gsk_[A-Za-z0-9]{20,}|"
                          r"(api_key|API_KEY)\s*=\s*['\"][^'\"]+['\"])")
    for path in [*(ROOT / "app").rglob("*.py"), *(ROOT / "app").rglob("*.md")]:
        assert not key_like.search(path.read_text(encoding="utf-8")), path


def test_env_example_has_no_real_key_values():
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if re.match(r"^[A-Z_]*(KEY|SECRET)[A-Z_]*=", line):
            assert line.split("=", 1)[1].strip() == "", line.split("=")[0]


# ================================================================ 8. Tool binding with the installed LangChain

class ToolCallingModel(BaseChatModel):
    """Smallest real LangChain chat model that supports bind_tools, like provider models do."""

    @property
    def _llm_type(self) -> str:
        return "test"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="ok"))])

    def bind_tools(self, tools, **kwargs):
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], **kwargs)


def bound_names(runnable) -> set[str]:
    return {t["function"]["name"] for t in getattr(runnable, "kwargs", {}).get("tools", [])}


def test_every_tool_converts_to_a_tool_schema():
    names = {convert_to_openai_tool(t)["function"]["name"] for t in TOOLS}
    assert {"run_sql", "compute_kpis", "make_chart", "generate_mis_pdf", "send_report"} <= names


@pytest.mark.parametrize("agent, expected", [
    ("sql_agent", {"run_sql", "compute_kpis"}),
    ("data_analysis", {"compute_kpis"}),
    ("mis_report", {"compute_kpis", "make_chart", "generate_mis_pdf"}),
])
def test_each_agent_gets_only_its_own_tools(agent, expected):
    bound = bind_agent_tools(agent, ToolCallingModel())
    assert bound_names(bound) == expected
    assert bound.invoke("hi").content == "ok"


@pytest.mark.parametrize("agent", ["supervisor", "commentary"])
def test_supervisor_and_commentary_have_no_tools(agent):
    model = ToolCallingModel()
    assert bind_agent_tools(agent, model) is model


def test_no_agent_can_call_send_report():
    for agent, tools in AGENT_TOOLS.items():
        assert "send_report" not in {t.name for t in tools}, agent
        assert "send_report" not in bound_names(bind_agent_tools(agent, ToolCallingModel()))


def test_unknown_agent_is_rejected():
    with pytest.raises(ValueError):
        bind_agent_tools("delivery", ToolCallingModel())


def test_offline_model_still_binds_for_the_existing_graph():
    assert isinstance(bind_agent_tools("sql_agent", OfflineLLM()), OfflineLLM)
    assert llm_module.OfflineLLM().bind_tools(TOOLS) is not None


# ================================================================ Day 16: the model provider fails

class _FailingProvider:
    """A model whose every call fails the way a real provider can (quota, bad key, network)."""

    def with_structured_output(self, _schema):
        return self

    def bind_tools(self, _tools):
        return self

    def invoke(self, *_args, **_kwargs):
        raise RuntimeError("429 quota exceeded for key AIza-not-a-real-key")


@pytest.mark.parametrize("question, expected", [
    ("Show me the top 5 customers by gross margin.", "INR"),           # rules route it; commentary -> template
    ("hmm what about the thing", "which figure or report"),            # Supervisor fails -> asks
    ("Which product line grew fastest among repeat buyers?", "which figure or report"),
])
def test_a_failing_provider_never_breaks_a_request(question, expected, caplog):
    from app.graph import build_graph
    graph = build_graph(llm=_FailingProvider())
    with caplog.at_level("WARNING"):
        out = graph.invoke({"messages": [("user", question)]},
                           config={"configurable": {"thread_id": f"fail-{abs(hash(question))}"}})
    reply = out["messages"][-1].content
    assert expected.lower() in reply.lower()
    assert "AIza" not in reply and "AIza" not in caplog.text   # the provider's message is never shown or logged


def test_a_failing_provider_makes_the_sql_agent_give_up_plainly():
    from app.planning import SqlPlanError, plan_sql_with_llm
    with pytest.raises(SqlPlanError) as err:
        plan_sql_with_llm("anything", {"start": "2025-01-01", "end": "2025-01-31"}, _FailingProvider())
    assert "could not be reached" in str(err.value) and "AIza" not in str(err.value)
