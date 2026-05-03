import os
import ssl

from celery import Celery
from celery.signals import worker_ready, worker_shutdown

from worker.alerting import send_discord_alert
from worker.config import settings
from worker.heartbeat import start_heartbeat, stop_heartbeat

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


@worker_ready.connect
def on_worker_ready(**kwargs):
    start_heartbeat()


@worker_shutdown.connect
def on_worker_shutdown(**kwargs):
    stop_heartbeat()
    if os.environ.get("ENV_MODE") == "prod":
        send_discord_alert(
            title="워커 정상 종료 — ocr-worker",
            description=f"`{settings.WORKER_ID}` 워커가 종료되었습니다.",
            level="info",
            fields={"worker_id": settings.WORKER_ID},
        )
