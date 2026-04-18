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
            ("PROCESSING", None, "celery-task-1", None, "ocr-task-1"),
        )
        self.assertTrue(conn.closed)

    def test_update_ocr_task_status_passes_worker_id(self):
        """worker_id가 전달되면 SQL 파라미터에 포함됩니다."""
        cursor = _FakeCursor(rowcount=1)
        conn = _FakeConnection(cursor)

        with patch.object(ocr_db.psycopg2, "connect", return_value=conn):
            ocr_db.update_ocr_task_status(
                ocr_task_id="ocr-task-2",
                status="PROCESSING",
                celery_task_id="celery-task-2",
                worker_id="ocr-worker-1",
            )

        self.assertIn("worker_id", cursor.query)
        self.assertEqual(
            cursor.params,
            ("PROCESSING", None, "celery-task-2", "ocr-worker-1", "ocr-task-2"),
        )

    def test_update_ocr_task_status_worker_id_none_by_default(self):
        """worker_id 생략 시 None으로 전달되어 COALESCE로 기존 값이 유지됩니다."""
        cursor = _FakeCursor(rowcount=1)
        conn = _FakeConnection(cursor)

        with patch.object(ocr_db.psycopg2, "connect", return_value=conn):
            ocr_db.update_ocr_task_status(
                ocr_task_id="ocr-task-3",
                status="FAILED",
                error_code="OCR_FAILED",
            )

        # worker_id 위치(인덱스 3)가 None
        self.assertIsNone(cursor.params[3])


if __name__ == "__main__":
    unittest.main()
