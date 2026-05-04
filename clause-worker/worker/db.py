import logging
import os

import psycopg2
import psycopg2.pool
from psycopg2.extras import RealDictCursor

from worker.config import get_settings

logger = logging.getLogger(__name__)

_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_pid: int | None = None


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _pool, _pool_pid

    current_pid = os.getpid()
    if _pool is None or _pool_pid != current_pid:
        if _pool is not None:
            try:
                _pool.closeall()
            except Exception:
                logger.warning("기존 PostgreSQL connection pool 정리 실패", exc_info=True)

        settings = get_settings()
        _pool = psycopg2.pool.ThreadedConnectionPool(
            minconn=1,
            maxconn=2,
            dsn=settings.DATABASE_URL,
            cursor_factory=RealDictCursor,
            options="-c search_path=rag,public",
            connect_timeout=3,
        )
        _pool_pid = current_pid
    return _pool


def _ping_connection(conn) -> None:
    """pool에서 꺼낸 연결이 아직 살아있는지 확인한다."""
    if conn.closed:
        raise psycopg2.OperationalError("PostgreSQL connection is already closed")

    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
    finally:
        if not conn.closed:
            conn.rollback()


def _discard_connection(pool: psycopg2.pool.ThreadedConnectionPool, conn) -> None:
    try:
        pool.putconn(conn, close=True)
    except Exception:
        try:
            conn.close()
        except Exception:
            pass


def get_connection():
    last_error: Exception | None = None

    for _ in range(2):
        pool = _get_pool()
        conn = pool.getconn()
        try:
            _ping_connection(conn)
            return conn
        except psycopg2.Error as exc:
            last_error = exc
            logger.warning("죽은 PostgreSQL connection을 pool에서 제거합니다.", exc_info=True)
            _discard_connection(pool, conn)

    if last_error is not None:
        raise last_error
    raise RuntimeError("PostgreSQL connection을 가져오지 못했습니다.")


def release_connection(conn) -> None:
    close = bool(conn.closed)

    if not close:
        try:
            conn.rollback()
        except psycopg2.Error:
            close = True

    _get_pool().putconn(conn, close=close)
