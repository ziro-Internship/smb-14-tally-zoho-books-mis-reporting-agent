"""HTTP API and web chat channel for the MIS agent (Days 9-12).

Run:  uvicorn app.api:app --reload      then open http://127.0.0.1:8000/

Channel (Day 12): a local web chat page (GET /) that talks to the same endpoints any other channel
(Telegram, WhatsApp) would call. The caller's session ID is the LangGraph thread_id, so each chat keeps
its own memory and its own pending report.

House rules kept here:
- Approval before dispatch: /chat never sends. An MIS report pauses before send_report_node
  (interrupt_before), and only /approve, with a recorded decision, can let it go out.
- Secrets stay in .env: if APPROVER_KEY is set there, /approve needs it in the X-Approver-Key header.
- Errors returned to the caller are plain messages; details go to the server log only.
"""
import hmac
import logging
import os
from pathlib import Path as FilePath

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Path
from fastapi.responses import FileResponse, HTMLResponse
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field

from app.graph import build_graph, is_waiting_for_approval, pending_review, resume_approval
from app.tools import report_tool
from app.tracing import run_config

load_dotenv()
log = logging.getLogger(__name__)
app = FastAPI(title="MIS Agent API")
graph = build_graph()

THREAD_ID = r"^[A-Za-z0-9_.:+@-]{1,100}$"   # a chat ID, phone number or session ID
CHAT_PAGE = FilePath(__file__).parent / "static" / "chat.html"
PAUSED_REASON = "Requires accountant approval before sending."


class ChatIn(BaseModel):
    thread_id: str = Field(pattern=THREAD_ID)
    message: str = Field(min_length=1, max_length=4000)


class ApproveIn(BaseModel):
    thread_id: str = Field(pattern=THREAD_ID)
    approve: bool
    reviewer: str = Field(default="accountant", min_length=1, max_length=100)
    comment: str = Field(default="", max_length=1000)


def _config(thread_id: str, *tags: str) -> dict:
    """Day 15: the thread_id plus Langfuse tracing (session = thread_id) when its keys are set."""
    return run_config(thread_id, tags=["api", *tags])


def _run(step, what: str):
    """Run a graph call; a failure becomes a plain 500 message (details only in the server log)."""
    try:
        return step()
    except HTTPException:
        raise
    except Exception:
        log.exception("Agent failed while %s", what)
        raise HTTPException(status_code=500, detail=f"Sorry, something went wrong while {what}. Please try again.")


def _check_approver(key: str | None) -> None:
    expected = os.getenv("APPROVER_KEY", "")
    if expected and not hmac.compare_digest(key or "", expected):
        raise HTTPException(status_code=403, detail="Only the accountant can approve or reject reports.")


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
def chat_page():
    """Day 12 channel: the local web chat."""
    return HTMLResponse(CHAT_PAGE.read_text(encoding="utf-8"))


@app.post("/chat")
def chat(body: ChatIn):
    config = _config(body.thread_id, "chat")
    out = _run(lambda: graph.invoke({"messages": [HumanMessage(content=body.message)]}, config),
               "answering your message")
    paused = is_waiting_for_approval(graph, config)
    return {"status": "paused" if paused else "answered",
            "reason": PAUSED_REASON if paused else None,
            "reply": out["messages"][-1].content,
            "pending_action": out.get("pending_action")}


@app.get("/review/{thread_id}")
def review(thread_id: str = Path(pattern=THREAD_ID)):
    """Day 11: what the accountant checks before deciding: PDF path, recipient, the KPIs exactly as
    compute_kpis returned them, charts and commentary. Nothing is sent by looking."""
    details = pending_review(graph, _config(thread_id))
    return {"waiting": details is not None, "review": details}


@app.get("/review/{thread_id}/pdf")
def review_pdf(thread_id: str = Path(pattern=THREAD_ID)):
    """Day 12: the PDF waiting for approval in this thread, and only that one."""
    details = pending_review(graph, _config(thread_id))
    if not details or not details.get("pdf_path"):
        raise HTTPException(status_code=404, detail="No report is waiting for approval in this chat.")
    pdf = FilePath(details["pdf_path"]).resolve()
    if not pdf.is_relative_to(FilePath(report_tool.OUTPUT_DIR).resolve()) or not pdf.is_file():
        raise HTTPException(status_code=404, detail="The report file is not available.")
    return FileResponse(pdf, media_type="application/pdf", filename=pdf.name)


@app.post("/approve")
def approve(body: ApproveIn, x_approver_key: str | None = Header(default=None)):
    """The accountant's decision on the paused report. It is recorded first (resume_approval); only
    "approved" lets send_report_node run, and that node checks the approval record again."""
    _check_approver(x_approver_key)
    config = _config(body.thread_id, "approve")
    if not is_waiting_for_approval(graph, config):
        return {"status": "nothing_waiting", "reply": "Nothing is waiting for approval.", "pending_action": None}
    if not body.reviewer.strip():  # the report keeps waiting
        raise HTTPException(status_code=400, detail="Reviewer name is required.")
    out = _run(lambda: resume_approval(graph, config, body.approve, body.reviewer.strip(), body.comment),
               "recording the decision")
    delivery = out.get("delivery") or {}
    if not body.approve:
        status = "rejected"
    elif delivery.get("status") == "simulated_sent":
        status = "dispatched"
    else:
        status = "not_sent"
    return {"status": status, "reply": out["messages"][-1].content, "pending_action": out.get("pending_action")}
