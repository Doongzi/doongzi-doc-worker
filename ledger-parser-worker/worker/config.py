import os
from dataclasses import dataclass


@dataclass
class Settings:
    # Redis
    REDIS_URL: str = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    REDIS_PUBSUB_URL: str = os.environ.get("REDIS_PUBSUB_URL", "redis://localhost:6379/3")
    REDIS_CACHE_URL: str = os.environ.get("REDIS_CACHE_URL", "redis://localhost:6379/2")

    # S3
    S3_BUCKET_NAME: str = os.environ.get("S3_BUCKET_NAME", "")
    S3_ENDPOINT_URL: str = os.environ.get("S3_ENDPOINT_URL", "")
    AWS_REGION: str = os.environ.get("AWS_REGION", "ap-northeast-2")

    # PostgreSQL
    DATABASE_URL: str = os.environ.get("DATABASE_URL", "")

    # [MODE]
    ENV_MODE: str = os.environ.get("ENV_MODE", "local")

    # [알림 - Discord Webhook]
    DISCORD_ALERT_WEBHOOK_URL: str = os.environ.get("DISCORD_ALERT_WEBHOOK_URL", "")

    # 워커 식별자 (워커 heartbeat 키에 사용)
    WORKER_ID: str = os.environ.get("WORKER_ID", "ledger-parser-worker-default")


settings = Settings()
