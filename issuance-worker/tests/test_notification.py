import asyncio
import sys
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


from worker import notification as issuance_notification
from worker.models.enums import DocumentTypeEnum, TaskStatusEnum


class _FakeRedisClient:
    def __init__(self, publish_side_effect=None):
        self.publish_side_effect = publish_side_effect
        self.closed = False
        self.published = []

    def publish(self, channel, payload) -> None:
        self.published.append((channel, payload))
        if self.publish_side_effect is not None:
            raise self.publish_side_effect

    def close(self) -> None:
        self.closed = True


class _FakeScalarResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class _FakeNotificationSession:
    def __init__(self, issuance_task, nest):
        self.issuance_task = issuance_task
        self.nest = nest
        self.added = []
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def execute(self, _query):
        return _FakeScalarResult(self.issuance_task)

    async def get(self, _model, _id):
        return self.nest

    def add(self, obj) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.committed = True

    async def refresh(self, obj) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        if getattr(obj, "created_at", None) is None:
            obj.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)


class IssuanceWorkerNotificationTests(unittest.TestCase):
    def test_publish_notification_closes_client_after_success(self):
        user_id = uuid.uuid4()
        client = _FakeRedisClient()

        with patch.object(
            issuance_notification,
            "_get_pubsub_sync_client",
            return_value=client,
        ), patch.object(issuance_notification.logger, "info"), patch.object(
            issuance_notification.logger, "exception"
        ):
            issuance_notification._publish_notification(user_id, {"id": "notification-1"})

        self.assertEqual(len(client.published), 1)
        self.assertTrue(client.closed)

    def test_publish_notification_closes_client_after_publish_failure(self):
        user_id = uuid.uuid4()
        client = _FakeRedisClient(publish_side_effect=RuntimeError("publish failed"))

        with patch.object(
            issuance_notification,
            "_get_pubsub_sync_client",
            return_value=client,
        ), patch.object(issuance_notification.logger, "info"), patch.object(
            issuance_notification.logger, "exception"
        ) as logger_exception:
            issuance_notification._publish_notification(user_id, {"id": "notification-2"})

        self.assertEqual(len(client.published), 1)
        self.assertTrue(client.closed)
        logger_exception.assert_called_once()

    async def _run_create_and_publish(self, session, task_id):
        with patch.object(
            issuance_notification,
            "get_session_factory",
            return_value=lambda: session,
        ), patch.object(
            issuance_notification,
            "_publish_notification",
        ) as publish:
            await issuance_notification._create_and_publish_async(
                task_id,
                TaskStatusEnum.SUCCESS,
            )
        return publish

    def test_create_and_publish_skips_hidden_task(self):
        task_id = uuid.uuid4()
        task = SimpleNamespace(
            id=task_id,
            nest_id=uuid.uuid4(),
            document_type=DocumentTypeEnum.LEDGER,
            visible_to_user_at=None,
        )
        nest = SimpleNamespace(id=task.nest_id, user_id=uuid.uuid4())
        session = _FakeNotificationSession(task, nest)

        publish = asyncio.run(self._run_create_and_publish(session, task_id))

        self.assertEqual(session.added, [])
        publish.assert_not_called()

    def test_create_and_publish_allows_visible_auto_origin_task(self):
        task_id = uuid.uuid4()
        task = SimpleNamespace(
            id=task_id,
            nest_id=uuid.uuid4(),
            document_type=DocumentTypeEnum.LEDGER,
            visible_to_user_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        nest = SimpleNamespace(id=task.nest_id, user_id=uuid.uuid4())
        session = _FakeNotificationSession(task, nest)

        publish = asyncio.run(self._run_create_and_publish(session, task_id))

        self.assertEqual(len(session.added), 1)
        self.assertTrue(session.committed)
        publish.assert_called_once()


if __name__ == "__main__":
    unittest.main()
