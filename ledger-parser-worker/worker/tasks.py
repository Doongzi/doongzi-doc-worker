import logging
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from worker.celery_app import celery_app
from worker.config import settings
from worker.db import (
    update_file_parse_pending,
    update_file_parse_failed,
    update_file_parse_result,
    update_nest_violation_if_latest,
)
from worker.ledger_parser import LedgerParseError, SCHEMA_VERSION, parse_building_ledger_pdf
from worker.s3 import download_pdf
from worker.violation_detector import detect_violation_from_pdf

logger = logging.getLogger("ledger_parser.tasks")
VIOLATION_DETECT_FAILED = "VIOLATION_DETECT_FAILED"


def _failed_payload(
    error_code: str,
    ledger_type: str | None,
    file_id: str,
) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "document": {
            "document_type": "LEDGER",
            "ledger_type": ledger_type,
            "detected_ledger_type": None,
            "source_file_id": file_id,
        },
        "parse_quality": {
            "status": "FAILED",
            "warnings": [error_code],
            "error_code": error_code,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    }


def _processing_payload(
    *,
    ledger_type: str | None,
    file_id: str,
    celery_task_id: str | None,
) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "document": {
            "document_type": "LEDGER",
            "ledger_type": ledger_type,
            "detected_ledger_type": None,
            "source_file_id": file_id,
        },
        "parse_quality": {
            "status": "PROCESSING",
            "warnings": [],
            "worker_id": settings.WORKER_ID,
            "celery_task_id": celery_task_id,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    }


def _append_parse_warning(payload: dict, warning: str) -> None:
    parse_quality = payload.setdefault("parse_quality", {})
    warnings = parse_quality.setdefault("warnings", [])
    if isinstance(warnings, list) and warning not in warnings:
        warnings.append(warning)


@celery_app.task(
    name="ledger.parse_building_ledger_pdf",
    bind=True,
    max_retries=2,
    default_retry_delay=30,
)
def parse_building_ledger_pdf_task(
    self,
    file_id: str,
    s3_key: str,
    nest_id: str,
    ledger_type: str | None = None,
    address_road: str | None = None,
    address_detail: str | None = None,
) -> None:
    celery_task_id = self.request.id
    logger.info(
        "ledger parse task started: file_id=%s, nest_id=%s, s3_key=%s, celery_task_id=%s",
        file_id,
        nest_id,
        s3_key,
        celery_task_id,
    )

    tmp_path = None
    error_code = None

    try:
        try:
            update_file_parse_pending(
                file_id,
                _processing_payload(
                    ledger_type=ledger_type,
                    file_id=file_id,
                    celery_task_id=celery_task_id,
                ),
            )
        except Exception:
            logger.exception("ledger processing marker update failed: file_id=%s", file_id)

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            tmp_path = tmp.name

        try:
            download_pdf(s3_key, tmp_path)
        except Exception:
            error_code = "S3_DOWNLOAD_FAILED"
            raise

        try:
            payload = parse_building_ledger_pdf(
                pdf_path=tmp_path,
                file_id=file_id,
                ledger_type=ledger_type,
                address_road=address_road,
                address_detail=address_detail,
                violation=None,
            )
        except LedgerParseError as exc:
            error_code = exc.error_code
            raise
        except Exception:
            error_code = "PDFPLUMBER_PARSE_FAILED"
            raise

        violation = None
        try:
            violation = detect_violation_from_pdf(tmp_path)
            payload["signals"]["violation"] = {
                "is_violation": violation,
                "source": "detect_violation_from_pdf",
                "source_file_id": file_id,
            }
        except Exception:
            logger.exception("ledger violation detect failed: file_id=%s", file_id)
            _append_parse_warning(payload, VIOLATION_DETECT_FAILED)

        try:
            update_file_parse_result(file_id, payload)
        except Exception:
            error_code = "SAVE_FAILED"
            raise

        if violation is not None:
            try:
                update_nest_violation_if_latest(nest_id, file_id, violation)
            except Exception:
                logger.exception(
                    "nest violation update failed: nest_id=%s, file_id=%s",
                    nest_id,
                    file_id,
                )

        logger.info("ledger parse task completed: file_id=%s", file_id)

    except Exception as exc:
        logger.error(
            "ledger parse task error: file_id=%s, error_code=%s, error=%s",
            file_id,
            error_code or "UNKNOWN",
            exc,
        )
        is_last_retry = self.request.retries >= self.max_retries
        if is_last_retry:
            update_file_parse_failed(
                file_id,
                _failed_payload(error_code or "UNKNOWN", ledger_type, file_id),
            )
            return
        raise self.retry(exc=exc)

    finally:
        if tmp_path:
            Path(tmp_path).unlink(missing_ok=True)
