# syntax=docker/dockerfile:1
# clause-worker — CUDA 12.6 + PyTorch + sentence-transformers (GPU)
#
# 빌드:
#   docker build -t clause-worker .
#
# 실행:
#   docker compose up -d

FROM nvidia/cuda:12.6.3-cudnn-runtime-ubuntu22.04

# ── 시스템 패키지 ─────────────────────────────────────────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3.12 \
        python3.12-dev \
        python3-pip \
        python3.12-venv \
        libgomp1 \
        libreoffice \
    && ln -sf /usr/bin/python3.12 /usr/bin/python3 \
    && ln -sf /usr/bin/python3.12 /usr/bin/python \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# ── Python 패키지 ─────────────────────────────────────────────────────────────
COPY pyproject.toml /app/pyproject.toml

# 1) PyTorch CUDA 12.6
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir \
        torch --index-url https://download.pytorch.org/whl/cu126

# 2) 나머지 의존성
RUN pip install --no-cache-dir \
        celery==5.6.2 \
        redis==5.2.0 \
        psycopg2-binary \
        pgvector \
        sentence-transformers \
        python-dotenv \
        tiktoken

# ── 소스 복사 ─────────────────────────────────────────────────────────────────
COPY worker/ /app/worker/
COPY ingestion/ /app/ingestion/

# ── 환경 변수 기본값 ──────────────────────────────────────────────────────────
ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

# ── 실행 ──────────────────────────────────────────────────────────────────────
CMD ["celery", "-A", "worker.celery_app", "worker", "-Q", "clause", "--concurrency=1", "--loglevel=info"]
