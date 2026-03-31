import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

fake_psycopg2 = types.ModuleType("psycopg2")
fake_psycopg2.connect = lambda *args, **kwargs: None
sys.modules.setdefault("psycopg2", fake_psycopg2)


class _StubRedis:
    @classmethod
    def from_url(cls, *args, **kwargs):
        return None


fake_redis = types.ModuleType("redis")
fake_redis.Redis = _StubRedis
sys.modules.setdefault("redis", fake_redis)


from worker import notification as ocr_notification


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


class OcrWorkerNotificationTests(unittest.TestCase):
    def test_publish_closes_client_after_success(self):
        client = _FakeRedisClient()

        with patch.object(
            ocr_notification.Redis,
            "from_url",
            return_value=client,
        ), patch("builtins.print"):
            ocr_notification._publish("user-1", {"id": "notification-1"})

        self.assertEqual(len(client.published), 1)
        self.assertTrue(client.closed)

    def test_publish_closes_client_after_publish_failure(self):
        client = _FakeRedisClient(publish_side_effect=RuntimeError("publish failed"))

        with patch.object(
            ocr_notification.Redis,
            "from_url",
            return_value=client,
        ), patch("builtins.print"):
            ocr_notification._publish("user-2", {"id": "notification-2"})

        self.assertEqual(len(client.published), 1)
        self.assertTrue(client.closed)


if __name__ == "__main__":
    unittest.main()
