# 이관 출처: doongzi-backend/app/models/issuance.py
# relationship 제거: nest, file (FK 컬럼은 유지)
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .analysis import LLMReport as _LLMReport
from .base import Base, TimestampMixin
from .checklist import ChecklistStatus as _ChecklistStatus
from .enums import (
    DocumentTypeEnum,
    IssuanceErrorCodeEnum,
    IssuanceTriggeredByEnum,
    RegistryChangeStatusEnum,
    TaskStatusEnum,
)

_ = (_LLMReport, _ChecklistStatus)


class IssuanceTask(Base, TimestampMixin):
    """
    등기부등본/건축물대장 자동 발급 비동기 태스크의 상태를 추적하는 모델입니다.

    Description:
        - Celery 태스크가 시작되면 PENDING으로 생성되고, 완료/실패 시 상태가 업데이트됩니다.
        - 성공 시 file_id에 발급된 파일 레코드가 연결됩니다.
        - 실패 시 error_code에 실패 원인이 기록됩니다.
    """

    __tablename__ = "issuance_task"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    nest_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("nest.id", ondelete="CASCADE")
    )
    celery_task_id: Mapped[str | None] = mapped_column(String(255))

    status: Mapped[TaskStatusEnum] = mapped_column(
        Enum(TaskStatusEnum, native_enum=False),
        default=TaskStatusEnum.PENDING,
    )
    document_type: Mapped[DocumentTypeEnum] = mapped_column(
        Enum(DocumentTypeEnum, native_enum=False)
    )
    file_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("file.id", ondelete="SET NULL")
    )
    previous_file_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("file.id", ondelete="SET NULL"),
        nullable=True,
    )
    previous_report_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("llm_report.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_status_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("checklist_status.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_item_key: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_code: Mapped[IssuanceErrorCodeEnum | None] = mapped_column(
        Enum(IssuanceErrorCodeEnum, native_enum=False)
    )
    # PROCESSING 전환 시 issuance-worker가 자신의 ID를 기록. beat가 워커 heartbeat 키 조회 시 사용
    worker_id: Mapped[str | None] = mapped_column(String, nullable=True)
    triggered_by: Mapped[IssuanceTriggeredByEnum] = mapped_column(
        Enum(IssuanceTriggeredByEnum, native_enum=False, length=20),
        default=IssuanceTriggeredByEnum.AUTO,
        server_default="AUTO",
    )
    visible_to_user_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    issued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    change_status: Mapped[RegistryChangeStatusEnum | None] = mapped_column(
        Enum(RegistryChangeStatusEnum, native_enum=False, length=20),
        nullable=True,
    )
    change_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
