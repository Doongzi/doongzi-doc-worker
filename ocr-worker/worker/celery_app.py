import ssl

from celery import Celery
from worker.config import settings

celery_app = Celery(
    "ocr_worker",
    broker=settings.REDIS_URL,
    include=["worker.tasks"],
)

if settings.REDIS_URL.startswith("rediss://"):
    celery_app.conf.update(broker_use_ssl={"ssl_cert_reqs": ssl.CERT_NONE})

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Asia/Seoul",
    task_acks_late=True,          # 처리 완료 후 ack → 크래시 시 재시도 보장
    worker_prefetch_multiplier=1, # concurrency=1이므로 1개씩만 가져옴
    task_routes={"ocr.*": {"queue": "ocr"}},
)
