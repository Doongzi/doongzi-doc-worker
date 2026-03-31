import sys
import types
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


registry_stub = types.ModuleType("utils.automatic_issuance.registry_issuance")


class DuplicatePaymentError(Exception):
    pass


class MainPageLoadError(Exception):
    pass


class StubSimpleIrosBot:
    def __init__(self, *args, **kwargs) -> None:
        self.timestamp = "20260331T120000"

    def run(self, address: str) -> str:
        return "dummy.pdf"

    def quit(self) -> None:
        return None


registry_stub.DuplicatePaymentError = DuplicatePaymentError
registry_stub.MainPageLoadError = MainPageLoadError
registry_stub.SimpleIrosBot = StubSimpleIrosBot
sys.modules["utils.automatic_issuance.registry_issuance"] = registry_stub

ledger_stub = types.ModuleType("utils.building_ledger.building_ledger_issuance")


class StubBuildingLedgerBot:
    def __init__(self, *args, **kwargs) -> None:
        self.timestamp = "20260331T120000"

    def run(self, address: str) -> str:
        return "dummy.pdf"

    def quit(self) -> None:
        return None


ledger_stub.BuildingLedgerBot = StubBuildingLedgerBot
sys.modules["utils.building_ledger.building_ledger_issuance"] = ledger_stub

from worker import tasks as issuance_tasks
from worker.models.enums import OcrErrorCodeEnum, TaskStatusEnum


class _FakeScalarResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _FakeAsyncSession:
    def __init__(self, execute_result=None):
        self.execute_result = execute_result
        self.added = []
        self.commit_called = False
        self.flush_called = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def add(self, obj) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        self.flush_called = True
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
            if getattr(obj, "status", None) is None:
                obj.status = TaskStatusEnum.PENDING

    async def commit(self) -> None:
        self.commit_called = True

    async def execute(self, _query):
        return _FakeScalarResult(self.execute_result)


class _FakeBot:
    def __init__(self, *args, **kwargs) -> None:
        self.timestamp = "20260331T120000"

    def run(self, address: str) -> str:
        return "dummy.pdf"

    def quit(self) -> None:
        return None


class IssuanceWorkerTaskTests(unittest.IsolatedAsyncioTestCase):
    def test_run_registry_automation_with_retry_retries_main_page_error(self):
        issuance_task_id = uuid.uuid4()
        first_bot = Mock()
        first_bot.run.side_effect = MainPageLoadError("timeout")
        second_bot = Mock()
        second_bot.run.return_value = "dummy.pdf"

        with patch.object(
            issuance_tasks,
            "SimpleIrosBot",
            side_effect=[first_bot, second_bot],
        ), patch.object(
            issuance_tasks,
            "_quit_bot_safely",
        ) as quit_bot_mock, patch.object(
            issuance_tasks.time,
            "sleep",
        ):
            bot, pdf_path = issuance_tasks._run_registry_automation_with_retry(
                issuance_task_id=issuance_task_id,
                search_address="normalized-address",
                tmp_dir="tmp-dir",
            )

        self.assertIs(bot, second_bot)
        self.assertEqual(pdf_path, "dummy.pdf")
        quit_bot_mock.assert_called_once_with(first_bot, issuance_task_id)

    def test_run_registry_automation_with_retry_raises_after_max_attempts(self):
        issuance_task_id = uuid.uuid4()
        bot = Mock()
        bot.run.side_effect = MainPageLoadError("timeout")

        with patch.object(
            issuance_tasks,
            "SimpleIrosBot",
            side_effect=[bot, bot, bot],
        ), patch.object(
            issuance_tasks,
            "_quit_bot_safely",
        ) as quit_bot_mock, patch.object(
            issuance_tasks.time,
            "sleep",
        ):
            with self.assertRaises(MainPageLoadError):
                issuance_tasks._run_registry_automation_with_retry(
                    issuance_task_id=issuance_task_id,
                    search_address="normalized-address",
                    tmp_dir="tmp-dir",
                )

        self.assertEqual(quit_bot_mock.call_count, 3)

    def test_run_registry_automation_with_retry_does_not_retry_non_main_page_error(self):
        issuance_task_id = uuid.uuid4()
        bot = Mock()
        bot.run.side_effect = RuntimeError("automation failed")

        with patch.object(
            issuance_tasks,
            "SimpleIrosBot",
            return_value=bot,
        ), patch.object(
            issuance_tasks,
            "_quit_bot_safely",
        ) as quit_bot_mock:
            with self.assertRaises(RuntimeError):
                issuance_tasks._run_registry_automation_with_retry(
                    issuance_task_id=issuance_task_id,
                    search_address="normalized-address",
                    tmp_dir="tmp-dir",
                )

        quit_bot_mock.assert_called_once_with(bot, issuance_task_id)

    async def test_create_ocr_task_returns_created_id(self):
        fake_session = _FakeAsyncSession()

        with patch.object(
            issuance_tasks,
            "get_session_factory",
            return_value=lambda: fake_session,
        ):
            created_id = await issuance_tasks._create_ocr_task(
                nest_id=uuid.uuid4(),
                file_id=uuid.uuid4(),
            )

        self.assertTrue(fake_session.flush_called)
        self.assertTrue(fake_session.commit_called)
        self.assertEqual(len(fake_session.added), 1)
        self.assertEqual(created_id, fake_session.added[0].id)
        self.assertEqual(fake_session.added[0].status, TaskStatusEnum.PENDING)
        self.assertIsNone(fake_session.added[0].celery_task_id)

    async def test_mark_ocr_task_dispatch_failed_updates_existing_row(self):
        ocr_task = SimpleNamespace(
            id=uuid.uuid4(),
            status=TaskStatusEnum.PENDING,
            error_code=None,
        )
        fake_session = _FakeAsyncSession(execute_result=ocr_task)

        with patch.object(
            issuance_tasks,
            "get_session_factory",
            return_value=lambda: fake_session,
        ):
            await issuance_tasks._mark_ocr_task_dispatch_failed(ocr_task.id)

        self.assertTrue(fake_session.commit_called)
        self.assertEqual(ocr_task.status, TaskStatusEnum.FAILED)
        self.assertEqual(ocr_task.error_code, OcrErrorCodeEnum.DISPATCH_FAILED)

    async def test_issue_registry_task_async_dispatches_with_ocr_task_id(self):
        issuance_task_id = uuid.uuid4()
        nest_id = uuid.uuid4()
        file_id = uuid.uuid4()
        ocr_task_id = uuid.uuid4()
        send_task_mock = Mock(return_value=SimpleNamespace(id="celery-task-1"))
        create_and_publish_notification = AsyncMock()
        mark_dispatch_failed = AsyncMock()

        with patch.object(
            issuance_tasks,
            "_set_task_processing",
            AsyncMock(return_value=("도로명", "101호", nest_id)),
        ), patch.object(
            issuance_tasks, "SimpleIrosBot", _FakeBot
        ), patch.object(
            issuance_tasks, "build_s3_key", return_value="s3-key"
        ), patch.object(
            issuance_tasks, "upload_file"
        ), patch.object(
            issuance_tasks, "_save_success", AsyncMock(return_value=file_id)
        ), patch.object(
            issuance_tasks, "_create_ocr_task", AsyncMock(return_value=ocr_task_id)
        ), patch.object(
            issuance_tasks.celery_app, "send_task", send_task_mock
        ), patch.object(
            issuance_tasks,
            "create_and_publish_notification",
            create_and_publish_notification,
        ), patch.object(
            issuance_tasks,
            "_mark_ocr_task_dispatch_failed",
            mark_dispatch_failed,
        ), patch.object(
            issuance_tasks, "_quit_bot_safely"
        ):
            await issuance_tasks._issue_registry_task_async(issuance_task_id)

        self.assertEqual(send_task_mock.call_count, 1)
        call_kwargs = send_task_mock.call_args.kwargs
        self.assertEqual(call_kwargs["queue"], "ocr")
        self.assertEqual(
            call_kwargs["kwargs"]["ocr_task_id"],
            str(ocr_task_id),
        )
        create_and_publish_notification.assert_not_awaited()
        mark_dispatch_failed.assert_not_awaited()

    async def test_issue_registry_task_async_uses_normalized_search_address(self):
        issuance_task_id = uuid.uuid4()
        nest_id = uuid.uuid4()
        file_id = uuid.uuid4()
        ocr_task_id = uuid.uuid4()
        raw_address = (
            "\uc11c\uc6b8\ud2b9\ubcc4\uc2dc \uc131\ubd81\uad6c "
            "\uc815\ub989\ub3d9 206-110 \ubc18\uc11d\ub4dc\ub9bc\ube4c 1\uce35103\ud638"
        )
        normalized_address = (
            "\uc11c\uc6b8\ud2b9\ubcc4\uc2dc \uc131\ubd81\uad6c "
            "\uc815\ub989\ub3d9 206-110 1\uce35 103\ud638"
        )
        bot_instance = Mock(timestamp="20260331T120000")
        bot_instance.run = Mock(return_value="dummy.pdf")
        create_and_publish_notification = AsyncMock()
        mark_dispatch_failed = AsyncMock()

        with patch.object(
            issuance_tasks,
            "_set_task_processing",
            AsyncMock(return_value=(raw_address, None, nest_id)),
        ), patch.object(
            issuance_tasks,
            "build_registry_search_address",
            return_value=normalized_address,
        ) as normalize_mock, patch.object(
            issuance_tasks, "SimpleIrosBot", return_value=bot_instance
        ), patch.object(
            issuance_tasks, "build_s3_key", return_value="s3-key"
        ), patch.object(
            issuance_tasks, "upload_file"
        ), patch.object(
            issuance_tasks, "_save_success", AsyncMock(return_value=file_id)
        ), patch.object(
            issuance_tasks, "_create_ocr_task", AsyncMock(return_value=ocr_task_id)
        ), patch.object(
            issuance_tasks.celery_app,
            "send_task",
            return_value=SimpleNamespace(id="celery-task-1"),
        ), patch.object(
            issuance_tasks,
            "create_and_publish_notification",
            create_and_publish_notification,
        ), patch.object(
            issuance_tasks,
            "_mark_ocr_task_dispatch_failed",
            mark_dispatch_failed,
        ), patch.object(
            issuance_tasks, "_quit_bot_safely"
        ):
            await issuance_tasks._issue_registry_task_async(issuance_task_id)

        normalize_mock.assert_called_once_with(raw_address, None)
        bot_instance.run.assert_called_once_with(normalized_address)
        create_and_publish_notification.assert_not_awaited()
        mark_dispatch_failed.assert_not_awaited()

    async def test_issue_registry_task_async_marks_dispatch_failed_and_notifies_success(
        self,
    ):
        issuance_task_id = uuid.uuid4()
        nest_id = uuid.uuid4()
        file_id = uuid.uuid4()
        ocr_task_id = uuid.uuid4()
        create_and_publish_notification = AsyncMock()
        mark_dispatch_failed = AsyncMock()

        with patch.object(
            issuance_tasks,
            "_set_task_processing",
            AsyncMock(return_value=("도로명", "101호", nest_id)),
        ), patch.object(
            issuance_tasks, "SimpleIrosBot", _FakeBot
        ), patch.object(
            issuance_tasks, "build_s3_key", return_value="s3-key"
        ), patch.object(
            issuance_tasks, "upload_file"
        ), patch.object(
            issuance_tasks, "_save_success", AsyncMock(return_value=file_id)
        ), patch.object(
            issuance_tasks, "_create_ocr_task", AsyncMock(return_value=ocr_task_id)
        ), patch.object(
            issuance_tasks.celery_app,
            "send_task",
            side_effect=RuntimeError("dispatch failed"),
        ), patch.object(
            issuance_tasks,
            "create_and_publish_notification",
            create_and_publish_notification,
        ), patch.object(
            issuance_tasks,
            "_mark_ocr_task_dispatch_failed",
            mark_dispatch_failed,
        ), patch.object(
            issuance_tasks, "_quit_bot_safely"
        ):
            await issuance_tasks._issue_registry_task_async(issuance_task_id)

        mark_dispatch_failed.assert_awaited_once_with(ocr_task_id)
        create_and_publish_notification.assert_awaited_once_with(
            issuance_task_id,
            TaskStatusEnum.SUCCESS,
        )


if __name__ == "__main__":
    unittest.main()
