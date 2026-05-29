"""OCR worker용 알림 생성 및 Redis pub/sub 발행 헬퍼."""
import json
import logging
import uuid
from datetime import datetime

import psycopg2
from redis import Redis

from worker.config import settings

logger = logging.getLogger("ocr.notification")
MANUAL_UPLOAD_TRIGGER = "MANUAL_UPLOAD"

_SUCCESS_TITLE = "등기부등본 발급 완료"
_SUCCESS_MSG = "등기부등본이 성공적으로 발급되었습니다."
_FAILED_TITLE = "등기부등본 발급 실패"
_FAILED_MSG = "등기부등본 발급 중 오류가 발생했습니다."


def send_notification(file_id: str, status: str) -> None:
    """알림 생성 및 발행을 시도하되, 실패해도 OCR 처리를 중단시키지 않습니다."""
    try:
        _create_and_publish(file_id, status)
    except Exception:
        logger.exception("Notification creation failed (ignored): file_id=%s", file_id)


def _create_and_publish(file_id: str, status: str) -> None:
    """DB에 알림을 INSERT하고 Redis pub/sub으로 발행합니다."""
    conn = psycopg2.connect(settings.DATABASE_URL, connect_timeout=3)
    try:
        result = _insert_notification(conn, file_id, status)
    finally:
        conn.close()

    if result is None:
        return

    user_id, nest_id, issuance_task_id, notification_id, title, message, created_at = result

    payload = {
        "id": str(notification_id),
        "user_id": str(user_id),
        "nest_id": str(nest_id),
        "reference_type": "ISSUANCE",
        "reference_id": str(issuance_task_id) if issuance_task_id else None,
        "title": title,
        "message": message,
        "is_read": False,
        "created_at": created_at.isoformat(),
    }

    _publish(user_id, payload)


def _insert_notification(
    conn, file_id: str, status: str
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID | None, uuid.UUID, str, str, datetime] | None:
    """file_id로 nest/user를 조회한 뒤 notification 레코드를 INSERT합니다."""
    title = _SUCCESS_TITLE if status == "SUCCESS" else _FAILED_TITLE
    message = _SUCCESS_MSG if status == "SUCCESS" else _FAILED_MSG

    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT f.nest_id, n.user_id
                  FROM file f
                  JOIN nest n ON n.id = f.nest_id
                 WHERE f.id = %s
                """,
                (file_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise ValueError(f"file or nest not found: file_id={file_id}")
            nest_id, user_id = row

            cur.execute(
                """
                SELECT id, triggered_by
                  FROM issuance_task
                 WHERE file_id = %s
                 ORDER BY created_at DESC
                 LIMIT 1
                """,
                (file_id,),
            )
            task_row = cur.fetchone()
            issuance_task_id = None
            if task_row:
                issuance_task_id, triggered_by = task_row
                if triggered_by == MANUAL_UPLOAD_TRIGGER:
                    logger.info(
                        "Notification skipped for manual upload: file_id=%s, issuance_task_id=%s",
                        file_id,
                        issuance_task_id,
                    )
                    return None

            cur.execute(
                """
                INSERT INTO notification
                    (user_id, nest_id, reference_type, reference_id,
                     title, message, is_read, created_at, updated_at)
                VALUES
                    (%s, %s, 'ISSUANCE', %s, %s, %s, false, NOW(), NOW())
                RETURNING id, created_at
                """,
                (user_id, nest_id, issuance_task_id, title, message),
            )
            notification_id, created_at = cur.fetchone()

    logger.info(
        "Notification created: notification_id=%s, user_id=%s",
        notification_id,
        user_id,
    )
    return user_id, nest_id, issuance_task_id, notification_id, title, message, created_at


def _publish(user_id, payload: dict) -> None:
    """Redis pub/sub 채널에 알림 payload를 발행합니다."""
    client = None
    try:
        client = Redis.from_url(settings.REDIS_PUBSUB_URL, decode_responses=True)
        channel = f"notify:user:{user_id}"
        client.publish(channel, json.dumps(payload, default=str))
        logger.info("Redis publish completed: channel=%s", channel)
    except Exception:
        logger.exception("Redis publish failed (ignored): user_id=%s", user_id)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                logger.exception("Redis client close failed (ignored): user_id=%s", user_id)
