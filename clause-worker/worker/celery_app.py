import ssl

from celery import Celery

from worker.config import get_settings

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
