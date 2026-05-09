FROM python:3.11-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 && rm -rf /var/lib/apt/lists/*

COPY agent3_notifier/requirements.txt /app/agent3_notifier/requirements.txt
RUN pip install -r /app/agent3_notifier/requirements.txt

COPY shared /app/shared
COPY agent3_notifier /app/agent3_notifier

ENV PYTHONPATH=/app PORT=8003 REVIEW_UI_PORT=8004
EXPOSE 8003 8004

# Run both the A2A server and the review UI under a tiny supervisor.
COPY agent3_notifier/start.sh /usr/local/bin/start.sh
RUN chmod +x /usr/local/bin/start.sh

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; \
    sys.exit(0 if urllib.request.urlopen('http://localhost:8003/.well-known/agent.json', timeout=3).status==200 else 1)"

CMD ["/usr/local/bin/start.sh"]
