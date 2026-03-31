import json
import psycopg2
from worker.config import settings


def update_ocr_result(file_id: str, ocr_result: dict) -> None:
    """file 테이블의 ocr_text 컬럼을 JSONB로 업데이트한다."""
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
        print(f"[DB] ocr_text updated: file_id={file_id}", flush=True)
    finally:
        conn.close()


def update_ocr_task_status(
    ocr_task_id: str,
    status: str,
    error_code: str | None = None,
    celery_task_id: str | None = None,
) -> None:
    """ocr_task 테이블의 status / error_code를 ocr_task_id 기준으로 업데이트한다.

    OcrTask 레코드를 찾지 못하거나 DB 오류가 발생해도 예외를 전파하지 않는다.
    백엔드 DB 장애가 OCR 처리를 중단시키지 않도록 하기 위함이다.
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
                               updated_at = NOW()
                         WHERE id = %s
                        """,
                        (status, error_code, celery_task_id, ocr_task_id),
                    )
                    if cur.rowcount == 0:
                        print(
                            f"[DB] ocr_task not found (ignored): ocr_task_id={ocr_task_id}",
                            flush=True,
                        )
                        return
            print(
                f"[DB] ocr_task updated: ocr_task_id={ocr_task_id} status={status}"
                + (f" celery_task_id={celery_task_id}" if celery_task_id else "")
                + (f" error_code={error_code}" if error_code else ""),
                flush=True,
            )
        finally:
            conn.close()
    except Exception as exc:
        print(
            f"[DB] ocr_task 상태 업데이트 실패 (ignored): ocr_task_id={ocr_task_id} {exc}",
            flush=True,
        )
