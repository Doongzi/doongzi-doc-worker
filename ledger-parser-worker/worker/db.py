import json
import logging

import psycopg2

from worker.config import settings

logger = logging.getLogger("ledger_parser.db")


def _connect():
    return psycopg2.connect(settings.DATABASE_URL, connect_timeout=3)


def _update_file_ocr_text(file_id: str, payload: dict) -> None:
    conn = _connect()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE file SET ocr_text = %s WHERE id = %s",
                    (json.dumps(payload, ensure_ascii=False), file_id),
                )
                if cur.rowcount == 0:
                    raise ValueError(f"file not found: id={file_id}")
        logger.info("building ledger parse payload updated: file_id=%s", file_id)
    finally:
        conn.close()


def update_file_parse_pending(file_id: str, payload: dict) -> None:
    _update_file_ocr_text(file_id, payload)


def update_file_parse_result(file_id: str, payload: dict) -> None:
    _update_file_ocr_text(file_id, payload)


def update_file_parse_failed(file_id: str, payload: dict) -> None:
    _update_file_ocr_text(file_id, payload)


def get_latest_primary_ledger_file_id(nest_id: str) -> str | None:
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id
                  FROM file
                 WHERE nest_id = %s
                   AND document_type = 'LEDGER'
                   AND file_role = 'PRIMARY'
                   AND s3_url IS NOT NULL
                 ORDER BY created_at DESC, id DESC
                 LIMIT 1
                """,
                (nest_id,),
            )
            row = cur.fetchone()
            return str(row[0]) if row else None
    finally:
        conn.close()


def update_nest_violation_if_latest(
    nest_id: str,
    file_id: str,
    is_violation: bool,
) -> bool:
    latest_file_id = get_latest_primary_ledger_file_id(nest_id)
    if latest_file_id != file_id:
        logger.info(
            "skip stale nest violation update: nest_id=%s, file_id=%s, latest_file_id=%s",
            nest_id,
            file_id,
            latest_file_id,
        )
        return False

    conn = _connect()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE nest
                       SET is_violation_building = %s
                     WHERE id = %s
                    """,
                    (is_violation, nest_id),
                )
                if cur.rowcount == 0:
                    raise ValueError(f"nest not found: id={nest_id}")
        logger.info("nest violation updated: nest_id=%s, file_id=%s", nest_id, file_id)
        return True
    finally:
        conn.close()
