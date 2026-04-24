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
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends \
        python3.11 \
        python3.11-dev \
        python3-pip \
        libgomp1 \
        libreoffice \
    && ln -sf /usr/bin/python3.11 /usr/bin/python3 \
    && ln -sf /usr/bin/python3.11 /usr/bin/python

WORKDIR /app

# ── Python 패키지 ─────────────────────────────────────────────────────────────
COPY pyproject.toml /app/pyproject.toml

# 1) PyTorch CUDA 12.6 — pyproject.toml의 torch>=2.0 보다 먼저 설치해야
#    pip install . 시 PyPI CPU 버전으로 덮어씌워지는 것을 방지
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir \
        torch --index-url https://download.pytorch.org/whl/cu126

# 2) pyproject.toml 기준으로 나머지 의존성 설치
#    torch는 이미 설치되어 있으므로 pip이 재설치하지 않음
RUN pip install --no-cache-dir .

# ── 소스 복사 ─────────────────────────────────────────────────────────────────
COPY worker/ /app/worker/
COPY ingestion/ /app/ingestion/

# ── 환경 변수 기본값 ──────────────────────────────────────────────────────────
ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

# ── 실행 ──────────────────────────────────────────────────────────────────────
CMD ["celery", "-A", "worker.celery_app", "worker", "-Q", "clause", "--concurrency=1", "--loglevel=info"]
