import json
import logging

import psycopg2

from worker.config import settings

logger = logging.getLogger("ocr.db")


def update_ocr_result(file_id: str, ocr_result: dict) -> None:
    """file 테이블의 ocr_text 컬럼을 JSONB로 업데이트합니다."""
    conn = psycopg2.connect(settings.DATABASE_URL, connect_timeout=3)
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE file SET ocr_text = %s WHERE id = %s",
                    (json.dumps(ocr_result, ensure_ascii=False), file_id),
                )
                if cur.rowcount == 0:
                    raise ValueError(f"file not found: id={file_id}")
        logger.info("ocr_text updated: file_id=%s", file_id)
    finally:
        conn.close()


def update_ocr_task_status(
    ocr_task_id: str,
    status: str,
    error_code: str | None = None,
    celery_task_id: str | None = None,
    worker_id: str | None = None,
) -> None:
    """ocr_task 테이블의 status / error_code를 ocr_task_id 기준으로 업데이트합니다.

    OcrTask 레코드를 찾지 못하거나 DB 오류가 발생해도 예외를 전파하지 않습니다.
    백엔드 DB 장애가 OCR 처리를 중단시키지 않도록 하기 위함입니다.
    """
    try:
        conn = psycopg2.connect(settings.DATABASE_URL, connect_timeout=3)
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE ocr_task
                           SET status     = %s,
                               error_code = %s,
                               celery_task_id = COALESCE(%s, celery_task_id),
                               worker_id  = COALESCE(%s, worker_id),
                               updated_at = NOW()
                         WHERE id = %s
                        """,
                        (status, error_code, celery_task_id, worker_id, ocr_task_id),
                    )
                    if cur.rowcount == 0:
                        logger.warning(
                            "ocr_task not found (ignored): ocr_task_id=%s",
                            ocr_task_id,
                        )
                        return
            logger.info(
                "ocr_task updated: ocr_task_id=%s, status=%s%s%s%s",
                ocr_task_id,
                status,
                f", celery_task_id={celery_task_id}" if celery_task_id else "",
                f", worker_id={worker_id}" if worker_id else "",
                f", error_code={error_code}" if error_code else "",
            )
        finally:
            conn.close()
    except Exception:
        logger.exception(
            "ocr_task status update failed (ignored): ocr_task_id=%s",
            ocr_task_id,
        )