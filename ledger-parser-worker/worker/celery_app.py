import ssl

from celery import Celery
from celery.signals import worker_ready, worker_shutdown

from worker.alerting import send_discord_alert
from worker.config import settings
from worker.heartbeat import start_heartbeat, stop_heartbeat

celery_app = Celery(
    "ledger_parser_worker",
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
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_routes={"ledger.*": {"queue": "ledger_parse"}},
)


@worker_ready.connect
def on_worker_ready(**kwargs):
    start_heartbeat()


@worker_shutdown.connect
def on_worker_shutdown(**kwargs):
    stop_heartbeat()
    send_discord_alert(
        title="건축물대장 파서 워커 정상 종료",
        description=f"`{settings.WORKER_ID}` 워커가 정상적으로 종료되었습니다.",
        level="info",
        fields={"worker_id": settings.WORKER_ID},
    )
