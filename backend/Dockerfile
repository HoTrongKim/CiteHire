# syntax=docker/dockerfile:1.7
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN groupadd --gid 10001 appgroup \
    && useradd --uid 10001 --gid appgroup --shell /usr/sbin/nologin --create-home appuser \
    && mkdir -p /data/files \
    && chown -R appuser:appgroup /app /data/files

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=appuser:appgroup . .

USER appuser

# Target 1: FastAPI Business REST API
FROM base AS api
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=10 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]

# Target 2: Isolated AI / RAG Evidence Service (NO PostgreSQL credentials)
FROM base AS rag
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=10 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"
CMD ["uvicorn", "rag:app", "--host", "0.0.0.0", "--port", "8000"]

# Target 3: Async CV Ingestion & Purge Worker (C18: zero DB credentials, A-02 liveness healthcheck)
FROM base AS worker
HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=3 \
    CMD python -c "import os, time; p=os.getenv('WORKER_HEALTH_FILE', '/tmp/worker.alive'); assert os.path.exists(p) and (time.time() - os.path.getmtime(p)) < 45"
CMD ["python", "worker.py"]

# Target 4: Transactional Outbox Relay (R07, C07, C08, C18: zero DB credentials)
FROM base AS relay
HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=3 \
    CMD python -c "import os, time; p=os.getenv('RELAY_HEALTH_FILE', '/tmp/relay.alive'); assert os.path.exists(p) and (time.time() - os.path.getmtime(p)) < 45"
CMD ["python", "outbox_relay.py"]

# Default multi-role runtime target for PaaS builds (e.g. Railway) that override CMD via startCommand
FROM base AS runtime
EXPOSE 8000
HEALTHCHECK NONE
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
