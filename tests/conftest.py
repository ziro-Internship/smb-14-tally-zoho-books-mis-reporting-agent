import sys
from pathlib import Path

# Make "import app" work when running pytest from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


# Day 15: tests never send traces to Langfuse, even when real keys are in .env (app.api loads it).
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_tracing(monkeypatch):
    from app import tracing

    monkeypatch.setenv("MIS_TRACING", "off")
    monkeypatch.delenv("MIS_CLIENT_CONFIG", raising=False)   # Day 17: tests use the default client unless they say
    tracing.reset()
    yield
    tracing.reset()
