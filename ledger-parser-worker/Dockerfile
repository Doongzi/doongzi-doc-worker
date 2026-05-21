# syntax=docker/dockerfile:1
# Ledger Parser Worker (CPU)

FROM python:3.11-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

COPY worker/ /app/worker/

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

CMD ["celery", "-A", "worker.celery_app", "worker", "-Q", "ledger_parse", "--concurrency=1", "--loglevel=info"]
