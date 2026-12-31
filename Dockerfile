# Day 16: deploy. FastAPI + LangGraph agent in one container.
# No system libraries are needed: PDFs are built with ReportLab and charts with Matplotlib (both pip
# wheels), and the books are CSVs loaded into an in-memory, read-only SQLite, so there is no database
# server or driver.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MPLBACKEND=Agg \
    MPLCONFIGDIR=/tmp/matplotlib

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

# .dockerignore keeps .env, .venv and outputs/ out of the image.
COPY . .

# Run as a non-root user; it may write only to outputs/ (charts, PDFs, the simulated delivery log).
RUN useradd --create-home --uid 10001 agent \
    && mkdir -p /app/outputs \
    && chown -R agent:agent /app/outputs
USER agent

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

# Hosts such as Render, Railway and Fly.io set $PORT; locally it is 8000.
CMD ["sh", "-c", "exec uvicorn app.api:app --host 0.0.0.0 --port ${PORT:-8000}"]
