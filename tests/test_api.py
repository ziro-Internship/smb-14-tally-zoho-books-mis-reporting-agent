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
    assert r == {"status": "nothing_waiting", "reply": "Nothing is waiting for approval.", "pending_action": None}


# ================================================================ Day 12: the web chat channel

MIS = "Prepare the weekly MIS report"


def sent(out_dir):
    return (out_dir / "deliveries.jsonl").exists()


def test_web_chat_page_is_served():
    r = client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    page = r.text
    assert "<title>MIS agent chat</title>" in page and 'id="ask"' in page
    assert "/chat" in page and "/approve" in page and "/review/" in page
    assert "<script src" not in page          # no external scripts
    assert ".innerHTML" not in page           # replies are shown as plain text only


def test_chat_returns_answered_status_for_a_question():
    r = client.post("/chat", json={"thread_id": "web-q", "message": "top 5 customers by gross margin"}).json()
    assert r["status"] == "answered" and r["reason"] is None
    assert r["reply"].startswith("Top 5 customers by gross margin")


def test_chat_returns_paused_status_for_a_report(offline_graph):
    r = client.post("/chat", json={"thread_id": "web-mis", "message": MIS}).json()
    assert r["status"] == "paused" and r["reason"] == "Requires accountant approval before sending."
    assert r["pending_action"]["name"] == "send_report" and not sent(offline_graph)


def test_same_chat_id_keeps_memory_and_other_ids_do_not():
    client.post("/chat", json={"thread_id": "+919876500001", "message": "top 5 customers by gross margin"})
    r = client.post("/chat", json={"thread_id": "+919876500001", "message": "What about last month?"}).json()
    assert "November 2025" in r["reply"]
    r = client.post("/chat", json={"thread_id": "+919876500002", "message": "What about last month?"}).json()
    assert r["status"] == "answered" and "Top 5" not in r["reply"]


def test_approve_returns_dispatched(offline_graph):
    client.post("/chat", json={"thread_id": "web-ok", "message": MIS})
    r = client.post("/approve", json={"thread_id": "web-ok", "approve": True, "reviewer": "Test Accountant"}).json()
    assert r["status"] == "dispatched" and "simulated" in r["reply"] and sent(offline_graph)


def test_reject_returns_rejected_and_sends_nothing(offline_graph):
    client.post("/chat", json={"thread_id": "web-no", "message": MIS})
    r = client.post("/approve", json={"thread_id": "web-no", "approve": False, "reviewer": "Test Accountant"}).json()
    assert r["status"] == "rejected" and not sent(offline_graph)
    again = client.post("/approve", json={"thread_id": "web-no", "approve": True}).json()
    assert again["status"] == "nothing_waiting" and not sent(offline_graph)


def test_waiting_pdf_can_be_opened_for_review():
    client.post("/chat", json={"thread_id": "web-pdf", "message": MIS})
    r = client.get("/review/web-pdf/pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF")


def test_no_pdf_without_a_waiting_report():
    assert client.get("/review/web-none/pdf").status_code == 404
    client.post("/chat", json={"thread_id": "web-done", "message": MIS})
    client.post("/approve", json={"thread_id": "web-done", "approve": True})
    assert client.get("/review/web-done/pdf").status_code == 404  # only a report still waiting


def test_approver_key_is_required_when_set(monkeypatch, offline_graph):
    monkeypatch.setenv("APPROVER_KEY", "test-approver-key")
    client.post("/chat", json={"thread_id": "web-key", "message": MIS})
    for headers in ({}, {"X-Approver-Key": "wrong"}):
        r = client.post("/approve", json={"thread_id": "web-key", "approve": True}, headers=headers)
        assert r.status_code == 403 and "test-approver-key" not in r.text
    assert not sent(offline_graph)
    r = client.post("/approve", json={"thread_id": "web-key", "approve": True},
                    headers={"X-Approver-Key": "test-approver-key"})
    assert r.json()["status"] == "dispatched"


def test_blank_reviewer_is_refused_and_the_report_keeps_waiting(offline_graph):
    client.post("/chat", json={"thread_id": "web-blank", "message": MIS})
    r = client.post("/approve", json={"thread_id": "web-blank", "approve": True, "reviewer": "   "})
    assert r.status_code == 400 and not sent(offline_graph)
    assert client.get("/review/web-blank").json()["waiting"] is True


@pytest.mark.parametrize("thread_id", ["", "a b", "../etc", "x" * 101, "<script>"])
def test_bad_thread_ids_are_refused(thread_id):
    assert client.post("/chat", json={"thread_id": thread_id, "message": "hi"}).status_code == 422


def test_agent_errors_are_plain_messages(monkeypatch):
    class Broken:
        def invoke(self, *_a, **_k):
            raise RuntimeError("secret detail: C:/private/path API_KEY=abc")

        def get_state(self, *_a, **_k):
            raise RuntimeError("never reached")

    monkeypatch.setattr(api, "graph", Broken())
    r = client.post("/chat", json={"thread_id": "web-err", "message": "hello"})
    assert r.status_code == 500 and "something went wrong" in r.json()["detail"]
    assert "secret" not in r.text and "API_KEY" not in r.text and "private" not in r.text
