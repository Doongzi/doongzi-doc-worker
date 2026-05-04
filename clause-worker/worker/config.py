import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

_env_mode = os.environ.get("ENV_MODE", "local")
_env_file = Path(__file__).resolve().parent.parent / f".env.{_env_mode}"
load_dotenv(_env_file)


class Settings:
    """Celery worker 환경 설정. 환경변수에서 값을 읽어 클래스 변수로 노출."""

    # Redis
    REDIS_URL: str = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    REDIS_BACKEND_URL: str = os.environ.get("REDIS_BACKEND_URL", "redis://localhost:6379/1")
    REDIS_TLS: bool = os.environ.get("REDIS_TLS", "false").lower() == "true"

    # PostgreSQL (psycopg2, rag 스키마)
    DATABASE_URL: str = os.environ.get("DATABASE_URL", "")

    # 모델 경로 (로컬 캐시 or HuggingFace hub)
    EMBED_MODEL: str = os.environ.get("EMBED_MODEL", "intfloat/multilingual-e5-large")
    RERANKER_MODEL: str = os.environ.get("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3")

    # RAG 파라미터
    RETRIEVAL_TOP_K: int = int(os.environ.get("RETRIEVAL_TOP_K", "20"))
    RERANK_TOP_N: int = int(os.environ.get("RERANK_TOP_N", "5"))

    # [MODE]
    ENV_MODE: str = os.environ.get("ENV_MODE", "local")

    # [알림 - Discord Webhook]
    DISCORD_ALERT_WEBHOOK_URL: str = os.environ.get("DISCORD_ALERT_WEBHOOK_URL", "")

    # 워커 식별자 (워커 heartbeat 키에 사용)
    WORKER_ID: str = os.environ.get("WORKER_ID", "clause-worker-default")
    # Redis cache DB (DB 2) — 워커 heartbeat 신호 저장용
    REDIS_CACHE_URL: str = os.environ.get("REDIS_CACHE_URL", "redis://localhost:6379/2")


@lru_cache
def get_settings() -> Settings:
    """Settings 싱글턴 반환 (lru_cache로 최초 1회만 생성)."""
    return Settings()
