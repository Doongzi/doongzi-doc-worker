import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

fake_celery_app_module = types.ModuleType("worker.celery_app")


class _FakeCeleryApp:
    def task(self, *args, **kwargs):
        def decorator(func):
            return func

        return decorator


fake_celery_app_module.celery_app = _FakeCeleryApp()

fake_config_module = types.ModuleType("worker.config")
fake_config_module.settings = SimpleNamespace(
    LAYOUT_DEVICE="gpu:0",
    TORCH_DEVICE="cuda",
    WORKER_ID="ocr-worker-test",
)

fake_s3_module = types.ModuleType("worker.s3")
fake_s3_module.download_pdf = lambda *args, **kwargs: None

fake_db_module = types.ModuleType("worker.db")
fake_db_module.update_ocr_result = lambda *args, **kwargs: None
fake_db_module.update_ocr_task_status = lambda *args, **kwargs: None

fake_notification_module = types.ModuleType("worker.notification")
fake_notification_module.send_notification = lambda *args, **kwargs: None

with patch.dict(
    sys.modules,
    {
        "worker.celery_app": fake_celery_app_module,
        "worker.config": fake_config_module,
        "worker.s3": fake_s3_module,
        "worker.db": fake_db_module,
        "worker.notification": fake_notification_module,
    },
):
    from worker import tasks as ocr_tasks


class _RetryRaised(Exception):
    pass


class _FakeTaskSelf:
    def __init__(self, task_id: str, retries: int, max_retries: int = 2) -> None:
        self.request = SimpleNamespace(id=task_id, retries=retries)
        self.max_retries = max_retries

    def retry(self, exc):
        return _RetryRaised(str(exc))


class OcrWorkerTaskTests(unittest.TestCase):
    def test_process_registry_document_updates_status_by_ocr_task_id_on_success(self):
        fake_self = _FakeTaskSelf(task_id="celery-task-1", retries=0)
        run_pipeline = types.ModuleType("run_pipeline")
        run_pipeline.run_ocr = Mock(return_value={"pages": []})
        update_status = Mock()

        with patch.dict(sys.modules, {"run_pipeline": run_pipeline}), patch.object(
            ocr_tasks, "download_pdf"
        ), patch.object(
            ocr_tasks, "update_ocr_result"
        ), patch.object(
            ocr_tasks, "send_notification"
        ) as send_notification, patch.object(
            ocr_tasks, "update_ocr_task_status", update_status
        ):
            ocr_tasks.process_registry_document(
                fake_self,
                file_id="file-1",
                s3_key="s3-key",
                ocr_task_id="ocr-task-1",
            )

        self.assertEqual(update_status.call_count, 2)
        self.assertEqual(update_status.call_args_list[0].args[:2], ("ocr-task-1", "PROCESSING"))
        self.assertEqual(update_status.call_args_list[0].kwargs["celery_task_id"], "celery-task-1")
        self.assertEqual(update_status.call_args_list[0].kwargs["worker_id"], "ocr-worker-test")
        self.assertEqual(update_status.call_args_list[1].args[:2], ("ocr-task-1", "SUCCESS"))
        self.assertEqual(update_status.call_args_list[1].kwargs["celery_task_id"], "celery-task-1")
        send_notification.assert_called_once_with("file-1", "SUCCESS")

    def test_process_registry_document_keeps_success_notification_on_last_retry(self):
        fake_self = _FakeTaskSelf(task_id="celery-task-9", retries=2, max_retries=2)
        run_pipeline = types.ModuleType("run_pipeline")
        run_pipeline.run_ocr = Mock(side_effect=RuntimeError("ocr failed"))
        update_status = Mock()

        with patch.dict(sys.modules, {"run_pipeline": run_pipeline}), patch.object(
            ocr_tasks, "download_pdf"
        ), patch.object(
            ocr_tasks, "send_notification"
        ) as send_notification, patch.object(
            ocr_tasks, "update_ocr_task_status", update_status
        ):
            # Last retry now returns gracefully instead of raising
            ocr_tasks.process_registry_document(
                fake_self,
                file_id="file-9",
                s3_key="s3-key",
                ocr_task_id="ocr-task-9",
            )

        self.assertEqual(update_status.call_args_list[0].args[:2], ("ocr-task-9", "PROCESSING"))
        self.assertEqual(update_status.call_args_list[1].args[:2], ("ocr-task-9", "FAILED"))
        self.assertEqual(update_status.call_args_list[1].kwargs["error_code"], "OCR_FAILED")
        self.assertEqual(update_status.call_args_list[1].kwargs["celery_task_id"], "celery-task-9")
        # User-facing notification remains SUCCESS because OCR is internal pre-processing.
        send_notification.assert_called_once_with("file-9", "SUCCESS")


if __name__ == "__main__":
    unittest.main()
