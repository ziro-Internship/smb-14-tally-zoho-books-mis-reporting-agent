"""Day 15: Langfuse tracing. No network: Langfuse is replaced by fakes, and a recording callback (the
same LangChain callback interface Langfuse's handler uses) shows what a trace would contain."""
import json
import sys
import types

import pytest
from fastapi.testclient import TestClient
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import HumanMessage

import app.api as api
from app import tracing
from app.graph import build_graph, resume_approval
from app.llm import OfflineLLM
from app.schemas import SqlPlan
from app.tools import chart_tool, delivery_tool, report_tool


@pytest.fixture(autouse=True)
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(chart_tool, "OUTPUT_DIR", tmp_path / "charts")
    monkeypatch.setattr(report_tool, "OUTPUT_DIR", tmp_path / "reports")
    monkeypatch.setattr(delivery_tool, "OUTPUT_DIR", tmp_path)
    monkeypatch.delenv("MIS_REPORT_DATE", raising=False)
    return tmp_path


class Recorder(BaseCallbackHandler):
    """Records the spans a tracing backend would receive."""

    def __init__(self):
        self.spans, self.outputs = [], []

    def on_chain_start(self, serialized, inputs, **kw):
        self.spans.append(("chain", kw.get("name") or (serialized or {}).get("name"), inputs))

    def on_tool_start(self, serialized, input_str, **kw):
        self.spans.append(("tool", kw.get("name") or (serialized or {}).get("name"), input_str))

    def on_chain_end(self, outputs, **kw):
        self.outputs.append(outputs)

    def on_tool_end(self, output, **kw):
        self.outputs.append(output)

    def names(self, kind=None):
        return [n for k, n, _ in self.spans if kind in (None, k)]

    def inputs_of(self, name):
        return [i for _, n, i in self.spans if n == name]


class FakeLLM:
    def __init__(self, *outputs):
        self.outputs = list(outputs)

    def with_structured_output(self, _schema):
        return self

    def invoke(self, _messages):
        if not self.outputs:
            raise ValueError("no more prepared outputs")
        return self.outputs.pop(0)


@pytest.fixture
def fake_langfuse(monkeypatch):
    """Tracing switched on with fake keys and a fake Langfuse package (no network)."""
    made = {"clients": [], "handlers": []}

    class FakeClient:
        def __init__(self, **kwargs):
            made["clients"].append(kwargs)

        def flush(self):
            made["flushed"] = True

    class FakeHandler(Recorder):
        def __init__(self, **_kwargs):
            super().__init__()
            made["handlers"].append(self)

    root = types.ModuleType("langfuse")
    root.Langfuse, root.get_client = FakeClient, lambda **_k: FakeClient()
    sub = types.ModuleType("langfuse.langchain")
    sub.CallbackHandler = FakeHandler
    monkeypatch.setitem(sys.modules, "langfuse", root)
    monkeypatch.setitem(sys.modules, "langfuse.langchain", sub)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test-public")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test-secret")
    monkeypatch.setenv("MIS_TRACING", "on")
    tracing.reset()
    return made


def ask(graph, config, text):
    return graph.invoke({"messages": [HumanMessage(content=text)]}, config)


# ---------------------------------------------------------------- on / off

def test_tracing_is_off_without_keys(monkeypatch):
    monkeypatch.setenv("MIS_TRACING", "on")
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    assert not tracing.tracing_enabled()
    assert tracing.run_config("t1") == {"configurable": {"thread_id": "t1"}, "run_name": "mis-agent"}


def test_mis_tracing_off_wins_over_keys(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-x")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-x")
    monkeypatch.setenv("MIS_TRACING", "off")
    assert not tracing.tracing_enabled() and "callbacks" not in tracing.run_config("t1")


def test_tracing_on_with_keys_adds_the_handler_and_session(fake_langfuse):
    extra = Recorder()
    config = tracing.run_config("chat-42", tags=["api"], callbacks=[extra])
    handler = fake_langfuse["handlers"][0]
    assert config["configurable"] == {"thread_id": "chat-42"}
    assert config["callbacks"] == [extra, handler]                      # eval counters are kept
    assert config["metadata"] == {"langfuse_session_id": "chat-42", "langfuse_tags": ["mis-agent", "api"]}
    assert fake_langfuse["clients"][0]["mask"] is tracing.mask           # masking switched on
    tracing.run_config("chat-43")
    assert len(fake_langfuse["handlers"]) == 1                           # one handler per process


def test_a_broken_tracing_setup_never_stops_the_agent(monkeypatch, fake_langfuse):
    def boom(**_kwargs):
        raise RuntimeError("cannot reach langfuse")

    monkeypatch.setattr(sys.modules["langfuse"], "Langfuse", boom)
    tracing.reset()
    config = tracing.run_config("t-broken")
    assert "callbacks" not in config
    out = ask(build_graph(OfflineLLM()), config, "What was revenue last month?")
    assert "Key figures for November 2025" in out["messages"][-1].content


def test_flush_sends_when_tracing_is_on(fake_langfuse):
    tracing.run_config("t-flush")
    tracing.flush()
    assert fake_langfuse.get("flushed") is True


# ---------------------------------------------------------------- masking

def test_mask_hides_the_approval_token_and_keys():
    data = {"approval_token": "abc123secret", "nested": [{"token": "t0k3n"}],
            "note": "key sk-lf-1234567890abcdef and pk-lf-abcdef123456 in text",
            "revenue": "17,88,827.00", "text": "a task-force on risk-free trade", "approval_status": "pending"}
    masked = tracing.mask(data=data)
    assert masked["approval_token"] == "***" and masked["nested"] == [{"token": "***"}]
    assert "sk-lf-" not in masked["note"] and "pk-lf-" not in masked["note"]
    assert masked["revenue"] == "17,88,827.00" and masked["text"] == data["text"]   # ordinary data untouched
    assert masked["approval_status"] == "pending"


def test_a_masked_report_state_contains_no_approval_token(out):
    graph = build_graph(OfflineLLM())
    config = {"configurable": {"thread_id": "mask-mis"}}
    state = ask(graph, config, "Prepare the weekly MIS report")
    token = state["approval_token"]
    assert token and token not in json.dumps(tracing.mask(data=state), default=str)


# ---------------------------------------------------------------- what a trace shows

def test_a_question_trace_shows_nodes_sql_and_compute_kpis():
    rec = Recorder()
    ask(build_graph(OfflineLLM()), tracing.run_config("trace-q", callbacks=[rec]),
        "Show me the top 5 customers by gross margin.")
    assert {"supervisor_node", "ad_hoc_qa_node", "sql_node", "kpi_node", "commentary_node"} <= set(rec.names("chain"))
    assert rec.names("tool").count("run_sql") == 4                      # invoices, items, payments, customers
    kpi_inputs = rec.inputs_of("compute_kpis")
    assert kpi_inputs and kpi_inputs[0]["rank_by"] == "gross_margin"
    assert kpi_inputs[0]["rows"]["invoices"] > 0                         # a row count, not the raw rows
    assert any(isinstance(o, dict) and o.get("top_customers_ranked_by") == "gross_margin" for o in rec.outputs)


def test_a_retry_loop_shows_in_the_trace():
    good = SqlPlan(query="SELECT invoice_id FROM invoices WHERE customer_id = :cid LIMIT 5",
                   params={"cid": "C022"}, explanation="C022's invoices")
    bad = SqlPlan(query="SELECT voucher_no FROM vouchers", params={}, explanation="x")
    rec = Recorder()
    ask(build_graph(FakeLLM(bad, good)), tracing.run_config("trace-retry", callbacks=[rec]), "list invoices for C022")
    assert rec.names("chain").count("ad_hoc_qa_node") == 2               # first try + one retry
    assert rec.names("tool") == ["run_sql"]                              # the bad query never ran


def test_a_report_trace_shows_chart_pdf_and_the_send(out):
    rec = Recorder()
    graph = build_graph(OfflineLLM())
    config = tracing.run_config("trace-mis", callbacks=[rec])
    ask(graph, config, "Prepare the weekly MIS report")
    assert {"compute_kpis", "make_chart", "generate_mis_pdf", "approval_node"} <= set(rec.names())
    assert "send_report" not in rec.names("tool")                        # paused: nothing sent
    resume_approval(graph, config, True, reviewer="Trace Test")
    assert "send_report" in rec.names("tool") and "send_report_node" in rec.names("chain")


def test_the_api_traces_each_call_as_a_session(monkeypatch, fake_langfuse):
    monkeypatch.setattr(api, "graph", build_graph(OfflineLLM()))
    client = TestClient(api.app)
    assert client.post("/chat", json={"thread_id": "api-trace", "message": "What was revenue last month?"}
                       ).json()["status"] == "answered"
    handler = fake_langfuse["handlers"][0]
    assert "kpi_node" in handler.names("chain") and "run_sql" in handler.names("tool")
    assert api._config("api-trace", "chat")["metadata"] == {"langfuse_session_id": "api-trace",
                                                            "langfuse_tags": ["mis-agent", "api", "chat"]}
