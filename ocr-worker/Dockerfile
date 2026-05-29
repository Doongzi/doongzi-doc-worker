# syntax=docker/dockerfile:1
# OCR Worker — CUDA 12.6 + PyTorch + PaddlePaddle GPU + Surya
#
# 빌드:
#   docker build -t ocr-worker .
#
# 실행:
#   docker compose up -d

FROM nvidia/cuda:12.6.3-cudnn-runtime-ubuntu22.04

# ── 시스템 패키지 ─────────────────────────────────────────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3.11 \
        python3.11-dev \
        python3-pip \
        python3.11-venv \
        libgl1 \
        libglib2.0-0 \
        libgomp1 \
    && ln -sf /usr/bin/python3.11 /usr/bin/python3 \
    && ln -sf /usr/bin/python3.11 /usr/bin/python \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# ── Python 패키지 ─────────────────────────────────────────────────────────────

# 1) PyTorch CUDA 12.6
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir \
        torch==2.11.0 --index-url https://download.pytorch.org/whl/cu126

# 2) PaddlePaddle GPU 3.3.0 (cu126 wheel은 CUDA 12.6~12.x 호환)
RUN pip install --no-cache-dir \
        paddlepaddle-gpu==3.3.0 \
        -i https://www.paddlepaddle.org.cn/packages/stable/cu126/

# 3) 나머지 의존성
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# ── 소스 복사 ─────────────────────────────────────────────────────────────────
COPY ppstructurev3/  /app/ppstructurev3/
COPY surya/          /app/surya/
COPY json_structure/ /app/json_structure/
COPY run_pipeline.py /app/
COPY worker/         /app/worker/

# ── 환경 변수 기본값 ──────────────────────────────────────────────────────────
ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=1 \
    FLAGS_call_stack_level=2 \
    LAYOUT_DEVICE=gpu:0 \
    TORCH_DEVICE=cuda

# ── 실행 ──────────────────────────────────────────────────────────────────────
CMD ["celery", "-A", "worker.celery_app", "worker", "-Q", "ocr", "--concurrency=1", "--loglevel=info"]
