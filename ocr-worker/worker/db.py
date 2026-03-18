import json
import psycopg2
from worker.config import settings


def update_ocr_result(file_id: str, ocr_result: dict) -> None:
    """file 테이블의 ocr_text 컬럼을 JSONB로 업데이트한다."""
    conn = psycopg2.connect(settings.DATABASE_URL)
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
