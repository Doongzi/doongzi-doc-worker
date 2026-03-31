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


from worker import db as ocr_db


class _FakeCursor:
    def __init__(self, rowcount: int = 1):
        self.rowcount = rowcount
        self.query = None
        self.params = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, query, params) -> None:
        self.query = query
        self.params = params


class _FakeConnection:
    def __init__(self, cursor: _FakeCursor):
        self._cursor = cursor
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def cursor(self):
        return self._cursor

    def close(self) -> None:
        self.closed = True


class OcrWorkerDbTests(unittest.TestCase):
    def test_update_ocr_task_status_updates_by_ocr_task_id(self):
        cursor = _FakeCursor(rowcount=1)
        conn = _FakeConnection(cursor)

        with patch.object(ocr_db.psycopg2, "connect", return_value=conn), patch(
            "builtins.print"
        ):
            ocr_db.update_ocr_task_status(
                ocr_task_id="ocr-task-1",
                status="PROCESSING",
                celery_task_id="celery-task-1",
            )

        self.assertIn("WHERE id = %s", cursor.query)
        self.assertEqual(
            cursor.params,
            ("PROCESSING", None, "celery-task-1", "ocr-task-1"),
        )
        self.assertTrue(conn.closed)


if __name__ == "__main__":
    unittest.main()
