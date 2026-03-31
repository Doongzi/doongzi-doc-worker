"""
Notification creation and Redis pub/sub publishing helpers for OCR worker.
"""
import json
import uuid
from datetime import datetime

import psycopg2
from redis import Redis

from worker.config import settings

_SUCCESS_TITLE = "등기부등본 발급 완료"
_SUCCESS_MSG = "등기부등본이 성공적으로 발급되었습니다."
_FAILED_TITLE = "등기부등본 발급 실패"
_FAILED_MSG = "등기부등본 발급 중 오류가 발생했습니다."


def send_notification(file_id: str, status: str) -> None:
    try:
        _create_and_publish(file_id, status)
    except Exception as exc:
        print(f"[Notification] creation failed (ignored): file_id={file_id} {exc}", flush=True)


def _create_and_publish(file_id: str, status: str) -> None:
    conn = psycopg2.connect(settings.DATABASE_URL, connect_timeout=3)
    try:
        result = _insert_notification(conn, file_id, status)
    finally:
        conn.close()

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
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID | None, uuid.UUID, str, str, datetime]:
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
                "SELECT id FROM issuance_task WHERE file_id = %s LIMIT 1",
                (file_id,),
            )
            task_row = cur.fetchone()
            issuance_task_id = task_row[0] if task_row else None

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

    print(
        f"[Notification] created: notification_id={notification_id} user_id={user_id}",
        flush=True,
    )
    return user_id, nest_id, issuance_task_id, notification_id, title, message, created_at


def _publish(user_id, payload: dict) -> None:
    client = None
    try:
        client = Redis.from_url(settings.REDIS_PUBSUB_URL, decode_responses=True)
        channel = f"notify:user:{user_id}"
        client.publish(channel, json.dumps(payload, default=str))
        print(f"[Notification] Redis publish completed: channel={channel}", flush=True)
    except Exception as exc:
        print(f"[Notification] Redis publish failed (ignored): user_id={user_id} {exc}", flush=True)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception as exc:
                print(
                    f"[Notification] Redis client close failed (ignored): user_id={user_id} {exc}",
                    flush=True,
                )
