import tempfile
from pathlib import Path

from worker.celery_app import celery_app
from worker.config import settings
from worker.s3 import download_pdf
from worker.db import update_ocr_result, update_ocr_task_status


@celery_app.task(
    name="ocr.process_registry_document",
    bind=True,
    max_retries=2,
    default_retry_delay=30,
)
def process_registry_document(self, file_id: str, s3_key: str) -> None:
    """
    1. S3에서 PDF 다운로드
    2. OCR 파이프라인 실행
    3. file.ocr_text 업데이트
    """
    celery_task_id = self.request.id
    print(f"[Task] 시작 file_id={file_id} s3_key={s3_key} celery_task_id={celery_task_id}", flush=True)

    tmp_path = None
    error_code = None

    try:
        update_ocr_task_status(celery_task_id, "PROCESSING")
        # run_pipeline은 무거운 ML 의존성을 가지므로 task 실행 시점에 import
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

        update_ocr_task_status(celery_task_id, "SUCCESS")
        print(f"[Task] 완료 file_id={file_id}", flush=True)

    except Exception as exc:
        print(f"[Task] 오류 file_id={file_id} error_code={error_code or 'UNKNOWN'}: {exc}", flush=True)
        is_last_retry = self.request.retries >= self.max_retries
        if is_last_retry:
            update_ocr_task_status(
                celery_task_id,
                "FAILED",
                error_code=error_code or "UNKNOWN",
            )
        raise self.retry(exc=exc)

    finally:
        if tmp_path:
            Path(tmp_path).unlink(missing_ok=True)
