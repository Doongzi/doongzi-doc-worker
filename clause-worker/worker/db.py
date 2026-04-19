import psycopg2
import psycopg2.pool
from psycopg2.extras import RealDictCursor

from worker.config import get_settings

_pool: psycopg2.pool.ThreadedConnectionPool | None = None


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _pool
    if _pool is None:
        settings = get_settings()
        _pool = psycopg2.pool.ThreadedConnectionPool(
            minconn=1,
            maxconn=2,
            dsn=settings.DATABASE_URL,
            cursor_factory=RealDictCursor,
            options="-c search_path=rag,public",
            connect_timeout=3,
        )
    return _pool


def get_connection():
    return _get_pool().getconn()


def release_connection(conn) -> None:
    _get_pool().putconn(conn)
