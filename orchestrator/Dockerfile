FROM python:3.11-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

COPY orchestrator/requirements.txt /app/orchestrator/requirements.txt
RUN pip install -r /app/orchestrator/requirements.txt

COPY shared /app/shared
COPY orchestrator /app/orchestrator

ENV PYTHONPATH=/app PORT=8000 ALLOWLIST_PATH=/app/orchestrator/allowlist.yaml
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request,sys; \
    sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health', timeout=3).status==200 else 1)"

CMD ["python", "-m", "orchestrator.main"]
