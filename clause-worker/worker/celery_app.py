import os
import ssl

from celery import Celery
from celery.signals import worker_process_init, worker_ready, worker_shutdown

from worker.alerting import send_discord_alert
from worker.config import get_settings
from worker.heartbeat import start_heartbeat, stop_heartbeat

settings = get_settings()

celery_app = Celery(
    "clause_worker",
    broker=settings.REDIS_URL,
    backend=settings.REDIS_BACKEND_URL,
    include=["worker.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Asia/Seoul",
    enable_utc=True,
    task_track_started=True,
    result_expires=3600,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_routes={"clause.*": {"queue": "clause"}},
)

if settings.REDIS_TLS:
    _ssl = {"ssl_cert_reqs": ssl.CERT_NONE}
    celery_app.conf.broker_use_ssl = _ssl
    celery_app.conf.redis_backend_use_ssl = _ssl


@worker_process_init.connect
def on_worker_process_init(**kwargs):
    from worker.embedder import get_embed_model, get_reranker_model
    get_embed_model()
    get_reranker_model()


@worker_ready.connect
def on_worker_ready(**kwargs):
    start_heartbeat()


@worker_shutdown.connect
def on_worker_shutdown(**kwargs):
    stop_heartbeat()
    if os.environ.get("ENV_MODE") == "prod":
        worker_id = get_settings().WORKER_ID
        send_discord_alert(
            title="워커 정상 종료 — clause-worker",
            description=f"`{worker_id}` 워커가 종료되었습니다.",
            level="info",
            fields={"worker_id": worker_id},
        )
