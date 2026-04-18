import logging
import tempfile
from pathlib import Path

from worker.celery_app import celery_app
from worker.config import settings
from worker.db import update_ocr_result, update_ocr_task_status
from worker.notification import send_notification
from worker.s3 import download_pdf

logger = logging.getLogger("ocr.tasks")


@celery_app.task(
    name="ocr.process_registry_document",
    bind=True,
    max_retries=2,
    default_retry_delay=30,
)
def process_registry_document(self, file_id: str, s3_key: str, ocr_task_id: str) -> None:
    """
    Input:
        - self (Task): 현재 Celery task 인스턴스
        - file_id (str): OCR 대상 File ID
        - s3_key (str): S3에 저장된 발급 PDF 키
        - ocr_task_id (str): 상태 추적용 OcrTask ID

    Output:
        - None

    Exception:
        - self.retry(): 최대 재시도 횟수 이전이면 재시도 예외를 발생시킴

    Description:
        - S3에서 발급된 PDF를 다운로드하고 OCR 파이프라인을 실행합니다.
        - OCR 결과를 file.ocr_text에 저장하고 ocr_task 상태를 갱신합니다.
        - 최종 재시도까지 실패하면 FAILED로 마감하되, 발급 자체는 성공이므로
          사용자에게는 성공 알림을 보냅니다.
    """
    celery_task_id = self.request.id
    logger.info(
        "OCR task started: ocr_task_id=%s, file_id=%s, s3_key=%s, celery_task_id=%s",
        ocr_task_id,
        file_id,
        s3_key,
        celery_task_id,
    )

    tmp_path = None
    error_code = None

    try:
        update_ocr_task_status(
            ocr_task_id,
            "PROCESSING",
            celery_task_id=celery_task_id,
            worker_id=settings.WORKER_ID,
        )

        # ML 의존성이 무거우므로 task 실행 시점에 lazy import
        from run_pipeline import run_ocr  # noqa: PLC0415

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            tmp_path = tmp.name

        download_pdf(s3_key, tmp_path)

        try:
            ocr_result = run_ocr(
                pdf_path=Path(tmp_path),
                document_id=file_id,
                layout_device=settings.LAYOUT_DEVICE,
                torch_device=settings.TORCH_DEVICE,
            )
        except Exception:
            error_code = "OCR_FAILED"
            raise

        try:
            update_ocr_result(file_id, ocr_result)
        except Exception:
            error_code = "SAVE_FAILED"
            raise

        update_ocr_task_status(
            ocr_task_id,
            "SUCCESS",
            celery_task_id=celery_task_id,
        )
        send_notification(file_id, "SUCCESS")
        logger.info("OCR task completed: file_id=%s", file_id)

    except Exception as exc:
        logger.error(
            "OCR task error: file_id=%s, error_code=%s, error=%s",
            file_id,
            error_code or "UNKNOWN",
            exc,
        )
        is_last_retry = self.request.retries >= self.max_retries
        if is_last_retry:
            update_ocr_task_status(
                ocr_task_id,
                "FAILED",
                error_code=error_code or "UNKNOWN",
                celery_task_id=celery_task_id,
            )
            # OCR은 추후 분석을 위한 선행 처리이므로 최종 OCR 실패가
            # 이미 성공한 발급 결과를 뒤집어서는 안 됨
            send_notification(file_id, "SUCCESS")
            return
        raise self.retry(exc=exc)

    finally:
        if tmp_path:
            Path(tmp_path).unlink(missing_ok=True)
