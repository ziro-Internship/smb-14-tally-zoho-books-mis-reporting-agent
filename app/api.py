"""HTTP API for your agent (Day 12). Run: uvicorn app.api:app --reload"""
from dotenv import load_dotenv
from fastapi import FastAPI
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field

from app.graph import build_graph, is_waiting_for_approval, resume_approval

load_dotenv()
app = FastAPI(title="Agent API")
graph = build_graph()


class ChatIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=4000)


class ApproveIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    approve: bool
    reviewer: str = Field(default="accountant", min_length=1, max_length=100)
    comment: str = Field(default="", max_length=1000)


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/chat")
def chat(body: ChatIn):
    out = graph.invoke({"messages": [HumanMessage(content=body.message)]}, {"configurable": {"thread_id": body.thread_id}})
    return {"reply": out["messages"][-1].content, "pending_action": out.get("pending_action")}


@app.post("/approve")
def approve(body: ApproveIn):
    """Day 9: the MIS flow pauses in approval_node (a LangGraph interrupt). This resumes it with the
    person's decision; only "approved" lets send_report_node run."""
    config = {"configurable": {"thread_id": body.thread_id}}
    if not is_waiting_for_approval(graph, config):
        return {"reply": "Nothing is waiting for approval.", "pending_action": None}
    out = resume_approval(graph, config, body.approve, body.reviewer, body.comment)
    return {"reply": out["messages"][-1].content, "pending_action": out.get("pending_action")}
