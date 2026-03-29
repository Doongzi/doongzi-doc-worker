# 이관 출처: doongzi-backend/app/domains/checklist/tasks.py (_get_task_session_factory)
import os

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from worker.config import get_settings

_task_engine = None
_task_session_factory = None
_task_engine_pid = None


def get_session_factory() -> async_sessionmaker:
    """
    PID별 SQLAlchemy async session factory를 반환합니다.
    prefork 환경에서 부모 PID의 엔진이 자식에 복제되는 것을 방지합니다.
    """
    global _task_engine, _task_session_factory, _task_engine_pid

    current_pid = os.getpid()
    if _task_session_factory is not None and _task_engine_pid == current_pid:
        return _task_session_factory

    settings = get_settings()
    _task_engine = create_async_engine(
        settings.DATABASE_URL,
        echo=False,
        poolclass=NullPool,
        pool_pre_ping=True,
    )
    _task_session_factory = async_sessionmaker(
        bind=_task_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    _task_engine_pid = current_pid
    return _task_session_factory
