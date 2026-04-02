import os
from dataclasses import dataclass


@dataclass
class Settings:
    # Redis
    REDIS_URL: str = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    REDIS_PUBSUB_URL: str = os.environ.get("REDIS_PUBSUB_URL", "redis://localhost:6379/3")

    # S3
    S3_BUCKET: str       = os.environ.get("S3_BUCKET", "")
    S3_ENDPOINT_URL: str = os.environ.get("S3_ENDPOINT_URL", "")  # 비우면 AWS 기본값
    AWS_REGION: str      = os.environ.get("AWS_REGION", "ap-northeast-2")

    # PostgreSQL
    DATABASE_URL: str = os.environ.get("DATABASE_URL", "")

    # Pipeline
    LAYOUT_DEVICE: str = os.environ.get("LAYOUT_DEVICE", "gpu:0")
    TORCH_DEVICE: str  = os.environ.get("TORCH_DEVICE", "cuda")


settings = Settings()
