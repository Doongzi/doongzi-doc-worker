import psycopg2
from psycopg2.extras import RealDictCursor

from worker.config import get_settings


def get_connection():
    """
    rag 스키마 작업용 psycopg2 커넥션 반환.
    Celery task 내에서 호출 시마다 새 커넥션 생성 (NullPool 패턴).
    search_path를 rag로 설정해 테이블명에 prefix 생략 가능.
    """
    settings = get_settings()
    conn = psycopg2.connect(
        settings.DATABASE_URL,
        cursor_factory=RealDictCursor,
        options="-c search_path=rag,public",
        connect_timeout=3,
    )
    return conn
