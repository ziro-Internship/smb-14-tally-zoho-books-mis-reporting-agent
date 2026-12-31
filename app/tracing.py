"""Observability with Langfuse (Day 15).

Tracing switches on by itself when LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set (in .env, never
committed), and is off otherwise, so tests, CI and the offline demo need no account. MIS_TRACING=off
turns it off even with keys.

What a trace shows, per conversation (session = the chat's thread_id):
- every graph node as a span (supervisor_node, ad_hoc_qa_node, sql_node, kpi_node, ...), with timings;
  a retried SQL Agent query shows up as ad_hoc_qa_node running again, with sql_error and retry_count;
- every run_sql call as a tool span, with the SQL, its parameters and the row count;
- compute_kpis, make_chart and generate_mis_pdf as spans (see traced()), so it is visible that Python
  did the maths and what figures the commentary was given;
- every LLM call (routing, SQL Agent, commentary) with its prompt, output and token usage, when a model
  is configured.

Secrets: the one-time approval token and anything that looks like a key are masked before anything
leaves the process, and tracing failures are logged and ignored: they never stop the agent.
"""
import logging
import os
import re
from collections.abc import Callable
from typing import Any

from langchain_core.runnables import RunnableLambda

log = logging.getLogger(__name__)

SECRET_FIELDS = {"approval_token", "token", "api_key", "secret", "secret_key", "password", "x_approver_key"}
SECRET_TEXT = re.compile(r"\b(sk-lf-|pk-lf-|sk-)[A-Za-z0-9_-]{6,}")
MASK = "***"

_handler = None          # one CallbackHandler per process, created on first use
_setup_failed = False


def tracing_enabled() -> bool:
    if os.getenv("MIS_TRACING", "on").strip().lower() in {"off", "0", "false", "no"}:
        return False
    return bool(os.getenv("LANGFUSE_PUBLIC_KEY", "").strip() and os.getenv("LANGFUSE_SECRET_KEY", "").strip())


def mask(*, data: Any, **_kwargs) -> Any:
    """Langfuse mask function: hide the approval token and key-like strings in everything traced."""
    if isinstance(data, dict):
        return {k: (MASK if str(k).lower() in SECRET_FIELDS and v else mask(data=v)) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return type(data)(mask(data=v) for v in data)
    if isinstance(data, str):
        return SECRET_TEXT.sub(MASK, data)
    return data


def _get_handler():
    """The Langfuse callback handler, or None when tracing is off or could not start."""
    global _handler, _setup_failed
    if not tracing_enabled() or _setup_failed:
        return None
    if _handler is None:
        try:
            from langfuse import Langfuse
            from langfuse.langchain import CallbackHandler

            Langfuse(mask=mask)               # the client the handler uses, with masking switched on
            _handler = CallbackHandler()
        except Exception:                     # a tracing problem must never break the agent
            _setup_failed = True
            log.warning("Langfuse tracing could not start; continuing without it.", exc_info=True)
            return None
    return _handler


def run_config(thread_id: str, *, tags: list[str] | None = None, callbacks: list | None = None) -> dict[str, Any]:
    """The graph config for one conversation: the thread_id (memory and approval), plus the Langfuse
    callback and session metadata when tracing is on. Extra callbacks (e.g. the eval token counter)
    are kept."""
    config: dict[str, Any] = {"configurable": {"thread_id": thread_id}, "run_name": "mis-agent"}
    all_callbacks = list(callbacks or [])
    handler = _get_handler()
    if handler is not None:
        all_callbacks.append(handler)
        config["metadata"] = {"langfuse_session_id": thread_id, "langfuse_tags": ["mis-agent", *(tags or [])]}
    if all_callbacks:
        config["callbacks"] = all_callbacks
    return config


def traced(name: str, inputs: dict[str, Any], work: Callable[[], Any]) -> Any:
    """Run `work()` as a named span (e.g. "compute_kpis"), showing `inputs` (a small summary, not the
    raw rows) and the result. Inside a graph run it nests under the current node; with tracing off
    it just runs."""
    return RunnableLambda(lambda _inputs: work(), name=name).invoke(inputs)


def flush() -> None:
    """Send queued traces now (the CLI and the evals call this before exiting)."""
    if _handler is None:
        return
    try:
        from langfuse import get_client

        get_client().flush()
    except Exception:
        log.warning("Langfuse flush failed.", exc_info=True)


def reset() -> None:
    """Forget the handler (tests)."""
    global _handler, _setup_failed
    _handler, _setup_failed = None, False
