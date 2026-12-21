"""send_report: SIMULATED delivery of an approved MIS report (Day 7).

Nothing is ever really emailed or messaged: delivery is written to outputs/deliveries.jsonl.
A real channel (SMTP, WhatsApp) can replace _deliver() later (Day 12), with its credentials in .env.

Human approval (DESIGN.md section 10):
1. request_approval(pdf_path)     -> an approval record with status "pending" and a one-time token.
2. record_decision(token, ...)    -> the accountant approves or rejects. This is plain Python called
                                     by the person's channel (/approve endpoint), never a tool, so the
                                     LLM cannot approve anything itself.
3. send_report(pdf_path, recipient, approval_token)
                                  -> sends ONLY if the token exists, its status is "approved", it was
                                     issued for this PDF, and the PDF has not changed since approval
                                     (same SHA-256). Each approval can be used once.
"""
import hashlib
import json
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from langchain_core.tools import tool

OUTPUT_DIR = Path(__file__).resolve().parents[2] / "outputs"
DECISIONS = ("approved", "rejected")
EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
PHONE = re.compile(r"^\+91\d{10}$")

# token -> approval record. Kept in memory for now; a persistent store comes with the Day 9-11 graph.
_approvals: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def file_sha256(path: Path | str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def request_approval(pdf_path: Path | str) -> dict[str, Any]:
    """Register a generated PDF for review. Returns the record, status "pending"."""
    path = Path(pdf_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Report {path.name} does not exist.")
    record = {"token": secrets.token_urlsafe(16), "pdf_path": str(path), "sha256": file_sha256(path),
              "status": "pending", "reviewer": None, "comment": None, "requested_at": _now(), "decided_at": None}
    with _lock:
        _approvals[record["token"]] = record
    return dict(record)


def record_decision(token: str, decision: str, reviewer: str, comment: str = "") -> dict[str, Any]:
    """The accountant's decision on a pending report. Only a person's channel should call this."""
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {DECISIONS}.")
    if not reviewer or not reviewer.strip():
        raise ValueError("reviewer is required.")
    with _lock:
        record = _approvals.get(token)
        if record is None:
            raise KeyError("Unknown approval token.")
        if record["status"] != "pending":
            raise ValueError(f"This report is already {record['status']}.")
        record.update(status=decision, reviewer=reviewer.strip(), comment=comment, decided_at=_now())
        return dict(record)


def approval_status(token: str) -> str:
    with _lock:
        record = _approvals.get(token)
        return record["status"] if record else "missing"


def _deliver(entry: dict[str, Any], out_dir: Path) -> None:
    """Simulation: append the delivery to outputs/deliveries.jsonl. No network, no credentials."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "deliveries.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def deliver_report(pdf_path: str, recipient: str, approval_token: str | None,
                   out_dir: Path | str | None = None) -> dict[str, Any]:
    """Check the approval and simulate delivery. Returns {"status": "simulated_sent" | "not_sent", ...}."""

    def refuse(reason: str) -> dict[str, Any]:
        return {"status": "not_sent", "reason": reason, "recipient": recipient, "report_path": pdf_path}

    recipient = (recipient or "").strip()
    if not (EMAIL.match(recipient) or PHONE.match(recipient)):
        return refuse("Recipient must be an email address or a +91 mobile number.")
    if not approval_token:
        return refuse("No approval. The accountant must approve this report before it can be sent.")
    try:
        path = Path(pdf_path).resolve()
    except (TypeError, OSError):
        return refuse("The report path is not valid.")

    with _lock:
        record = _approvals.get(approval_token)
        if record is None:
            return refuse("Approval not found. Request approval for this report first.")
        if record["status"] == "pending":
            return refuse("Approval is still pending. Waiting for the accountant's decision.")
        if record["status"] == "rejected":
            return refuse("The accountant rejected this report. Revise it and request approval again.")
        if record["status"] == "sent":
            return refuse("This approval was already used. Each approved report is sent once.")
        if record["status"] != "approved":
            return refuse("The report is not approved.")
        if record["pdf_path"] != str(path):
            return refuse("This approval is for a different report.")
        if not path.is_file() or file_sha256(path) != record["sha256"]:
            return refuse("The report changed after it was approved. It must be approved again.")

        delivery_id = f"SIM-{secrets.token_hex(4).upper()}"
        entry = {"delivery_id": delivery_id, "sent_at": _now(), "channel": "simulated",
                 "recipient": recipient, "report_path": str(path), "sha256": record["sha256"],
                 "approved_by": record["reviewer"]}
        _deliver(entry, Path(out_dir or OUTPUT_DIR))
        record["status"] = "sent"
    return {"status": "simulated_sent", "delivery_id": delivery_id, "recipient": recipient,
            "report_path": str(path), "approved_by": entry["approved_by"],
            "note": "Simulation only: no email or message was sent."}


@tool
def send_report(pdf_path: str, recipient: str, approval_token: str = "") -> str:
    """Send an APPROVED MIS report PDF to a recipient (simulated: nothing really leaves the system).

    approval_token comes from the accountant's approval, never from you. Without an approved token
    for this exact PDF, the report is not sent and the reason is returned. Ask the user to get the
    accountant's approval; do not retry with a made-up token.
    """
    return json.dumps(deliver_report(pdf_path, recipient, approval_token or None))
