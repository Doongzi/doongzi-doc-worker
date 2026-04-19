"""
워커 heartbeat 백그라운드 스레드.

워커가 30초마다 자신의 생존 신호를 Redis에 기록한다.
beat는 `worker:{worker_id}` 키의 TTL 만료 여부로 워커 생존을 판정한다.
"""
import json
import logging
import threading
from datetime import datetime, timezone

import redis

from worker.config import get_settings

logger = logging.getLogger("issuance.heartbeat")

HEARTBEAT_INTERVAL_SECONDS = 30
HEARTBEAT_TTL_SECONDS = 90  # 주기 × 3

_heartbeat_thread: threading.Thread | None = None
_stop_event = threading.Event()


def _run_heartbeat(worker_id: str, redis_url: str) -> None:
    """
    Input:
        - worker_id (str): Redis 키에 사용할 워커 식별자
        - redis_url (str): heartbeat를 기록할 Redis cache DB URL

    Output:
        없음

    Exception:
        - 없음 (Redis 연결 실패 시 로깅 후 재시도)

    Description:
        - HEARTBEAT_INTERVAL_SECONDS(30초)마다 `SETEX worker:{worker_id} 90 {json}`을 실행합니다.
        - _stop_event가 set되면 루프를 종료합니다.
        - Redis 연결 실패는 로깅하고 다음 주기에 재시도합니다.
    """
    client = redis.from_url(redis_url, decode_responses=True)
    key = f"worker:{worker_id}"

    logger.info("Heartbeat thread started: worker_id=%s, interval=%ds", worker_id, HEARTBEAT_INTERVAL_SECONDS)

    while not _stop_event.wait(timeout=HEARTBEAT_INTERVAL_SECONDS):
        try:
            payload = json.dumps({
                "worker_id": worker_id,
                "last_heartbeat_at": datetime.now(timezone.utc).isoformat(),
                "status": "alive",
            })
            client.setex(key, HEARTBEAT_TTL_SECONDS, payload)
            logger.debug("Heartbeat sent: key=%s", key)
        except Exception:
            logger.exception("Heartbeat failed: key=%s", key)

    logger.info("Heartbeat thread stopped: worker_id=%s", worker_id)


def start_heartbeat() -> None:
    """
    Input:
        없음

    Output:
        없음

    Exception:
        - 없음

    Description:
        - heartbeat 백그라운드 스레드를 시작합니다.
        - 이미 실행 중이면 아무 작업도 하지 않습니다.
        - Celery worker_ready 시그널 핸들러에서 호출합니다.
    """
    global _heartbeat_thread

    if _heartbeat_thread is not None and _heartbeat_thread.is_alive():
        return

    settings = get_settings()
    _stop_event.clear()
    _heartbeat_thread = threading.Thread(
        target=_run_heartbeat,
        args=(settings.WORKER_ID, settings.REDIS_CACHE_URL),
        daemon=True,
        name="issuance-heartbeat",
    )
    _heartbeat_thread.start()


def stop_heartbeat() -> None:
    """
    Input:
        없음

    Output:
        없음

    Exception:
        - 없음

    Description:
        - heartbeat 스레드에 종료 신호를 보내고 최대 5초 대기합니다.
        - Celery worker_shutdown 시그널 핸들러에서 호출합니다.
    """
    _stop_event.set()
    if _heartbeat_thread is not None:
        _heartbeat_thread.join(timeout=5)
