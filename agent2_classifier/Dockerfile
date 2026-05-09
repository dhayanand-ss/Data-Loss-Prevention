FROM python:3.11-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

COPY agent2_classifier/requirements.txt /app/agent2_classifier/requirements.txt
RUN pip install -r /app/agent2_classifier/requirements.txt

COPY shared /app/shared
COPY agent2_classifier /app/agent2_classifier

ENV PYTHONPATH=/app PORT=8002 POLICIES_DIR=/app/agent2_classifier/policies
EXPOSE 8002

HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 \
    CMD python -c "import urllib.request,sys; \
    sys.exit(0 if urllib.request.urlopen('http://localhost:8002/.well-known/agent.json', timeout=3).status==200 else 1)"

CMD ["python", "-m", "agent2_classifier.server"]
