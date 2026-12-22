"""Day 9: the API on top of the supervisor graph (offline model, outputs in tmp_path)."""
import pytest
from fastapi.testclient import TestClient

import app.api as api
from app.graph import build_graph
from app.llm import OfflineLLM
from app.tools import chart_tool, delivery_tool, report_tool

client = TestClient(api.app)


@pytest.fixture(autouse=True)
def offline_graph(tmp_path, monkeypatch):
    monkeypatch.setattr(chart_tool, "OUTPUT_DIR", tmp_path / "charts")
    monkeypatch.setattr(report_tool, "OUTPUT_DIR", tmp_path / "reports")
    monkeypatch.setattr(delivery_tool, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(api, "graph", build_graph(OfflineLLM()))  # never a paid model in tests
    return tmp_path


def test_health():
    assert client.get("/health").json() == {"ok": True}


def test_chat_answers_a_question():
    r = client.post("/chat", json={"thread_id": "api-q", "message": "top 5 customers by gross margin"}).json()
    assert r["reply"].startswith("Top 5 customers by gross margin")
    assert r["pending_action"] is None


def test_chat_and_approve(offline_graph):
    r = client.post("/chat", json={"thread_id": "api1", "message": "Prepare the weekly MIS report"}).json()
    assert r["pending_action"]["name"] == "send_report"
    assert not (offline_graph / "deliveries.jsonl").exists()
    r = client.post("/approve", json={"thread_id": "api1", "approve": True, "reviewer": "Test Accountant"}).json()
    assert "simulated" in r["reply"] and r["pending_action"] is None
    assert (offline_graph / "deliveries.jsonl").exists()


def test_chat_and_reject(offline_graph):
    client.post("/chat", json={"thread_id": "api2", "message": "Prepare the weekly MIS report"})
    r = client.post("/approve", json={"thread_id": "api2", "approve": False}).json()
    assert "not sent" in r["reply"]
    assert not (offline_graph / "deliveries.jsonl").exists()


def test_approve_with_nothing_waiting():
    r = client.post("/approve", json={"thread_id": "api-none", "approve": True}).json()
    assert r == {"reply": "Nothing is waiting for approval.", "pending_action": None}
