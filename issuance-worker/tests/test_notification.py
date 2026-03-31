import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


from worker import notification as issuance_notification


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


if __name__ == "__main__":
    unittest.main()
