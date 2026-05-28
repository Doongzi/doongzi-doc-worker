import json
import logging
import threading
from datetime import datetime, timezone

import redis

from worker.config import settings

logger = logging.getLogger("ledger_parser.heartbeat")

HEARTBEAT_INTERVAL_SECONDS = 30
HEARTBEAT_TTL_SECONDS = 90

_heartbeat_thread: threading.Thread | None = None
_stop_event = threading.Event()


def _run_heartbeat(worker_id: str, redis_url: str) -> None:
    client = redis.from_url(redis_url, decode_responses=True)
    key = f"worker:{worker_id}"

    logger.info(
        "Heartbeat thread started: worker_id=%s, interval=%ds",
        worker_id,
        HEARTBEAT_INTERVAL_SECONDS,
    )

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
    global _heartbeat_thread

    if _heartbeat_thread is not None and _heartbeat_thread.is_alive():
        return

    _stop_event.clear()
    _heartbeat_thread = threading.Thread(
        target=_run_heartbeat,
        args=(settings.WORKER_ID, settings.REDIS_CACHE_URL),
        daemon=True,
        name="ledger-parser-heartbeat",
    )
    _heartbeat_thread.start()


def stop_heartbeat() -> None:
    _stop_event.set()
    if _heartbeat_thread is not None:
        _heartbeat_thread.join(timeout=5)
