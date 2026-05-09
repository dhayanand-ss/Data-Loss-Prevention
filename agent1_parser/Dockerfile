FROM python:3.11-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

COPY agent1_parser/requirements.txt /app/agent1_parser/requirements.txt
RUN pip install -r /app/agent1_parser/requirements.txt

COPY shared /app/shared
COPY agent1_parser /app/agent1_parser

ENV PYTHONPATH=/app PORT=8001
EXPOSE 8001

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; \
    sys.exit(0 if urllib.request.urlopen('http://localhost:8001/.well-known/agent.json', timeout=3).status==200 else 1)"

CMD ["python", "-m", "agent1_parser.server"]
