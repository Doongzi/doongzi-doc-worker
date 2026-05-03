# 이관 출처: doongzi-backend/app/core/config.py
# 원본은 pydantic-settings 기반, issuance-worker는 python-dotenv + 일반 클래스
import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

_env_mode = os.environ.get("ENV_MODE", "local")
_env_file = Path(__file__).resolve().parent.parent / f".env.{_env_mode}"
load_dotenv(_env_file)


class Settings:
    # Redis
    REDIS_URL: str = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    REDIS_BACKEND_URL: str = os.environ.get("REDIS_BACKEND_URL", "redis://localhost:6379/1")
    REDIS_PUBSUB_URL: str = os.environ.get("REDIS_PUBSUB_URL", "redis://localhost:6379/3")
    REDIS_TLS: bool = os.environ.get("REDIS_TLS", "false").lower() == "true"

    # PostgreSQL (asyncpg)
    DATABASE_URL: str = os.environ.get("DATABASE_URL", "")

    # S3
    S3_BUCKET_NAME: str = os.environ.get("S3_BUCKET_NAME", "")
    AWS_REGION: str = os.environ.get("AWS_REGION", "ap-northeast-2")
    AWS_ACCESS_KEY_ID: str = os.environ.get("AWS_ACCESS_KEY_ID", "")
    AWS_SECRET_ACCESS_KEY: str = os.environ.get("AWS_SECRET_ACCESS_KEY", "")

    # IROS (등기부등본)
    IROS_PHONE_NUMBER: str = os.environ.get("IROS_PHONE_NUMBER", "")
    IROS_TEMPORARY_PASSWORD: str = os.environ.get("IROS_TEMPORARY_PASSWORD", "")
    PAYMENT_CODE_1: str = os.environ.get("PAYMENT_CODE_1", "")
    PAYMENT_CODE_2: str = os.environ.get("PAYMENT_CODE_2", "")
    PREPAYMENT_PASSWORD: str = os.environ.get("PREPAYMENT_PASSWORD", "")

    # EAIS (건축물대장)
    EAIS_ID: str = os.environ.get("EAIS_ID", "")
    EAIS_PASSWORD: str = os.environ.get("EAIS_PASSWORD", "")

    # [MODE]
    ENV_MODE: str = os.environ.get("ENV_MODE", "local")

    # [알림 - Discord Webhook]
    DISCORD_ALERT_WEBHOOK_URL: str = os.environ.get("DISCORD_ALERT_WEBHOOK_URL", "")

    # 워커 식별자 (워커 heartbeat 키 및 IssuanceTask.worker_id에 사용)
    WORKER_ID: str = os.environ.get("WORKER_ID", "issuance-worker-default")
    # Redis cache DB (DB 2) — 워커 heartbeat 신호 저장용
    REDIS_CACHE_URL: str = os.environ.get("REDIS_CACHE_URL", "redis://localhost:6379/2")


@lru_cache
def get_settings() -> Settings:
    return Settings()
