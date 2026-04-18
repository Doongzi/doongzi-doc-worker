# 이관 출처: doongzi-backend/app/models/ocr.py
# relationship 제거: nest, file (FK 컬럼은 유지)
import uuid

from sqlalchemy import Enum, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin
from .enums import OcrErrorCodeEnum, TaskStatusEnum


class OcrTask(Base, TimestampMixin):
    __tablename__ = "ocr_task"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    nest_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("nest.id", ondelete="CASCADE")
    )
    file_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("file.id", ondelete="CASCADE")
    )
    # Celery task 식별자. OCR 워커 시작 후 기록될 수 있으므로 nullable 유지
    celery_task_id: Mapped[str | None] = mapped_column(String(255))

    status: Mapped[TaskStatusEnum] = mapped_column(
        Enum(TaskStatusEnum, native_enum=False),
        default=TaskStatusEnum.PENDING,
    )
    error_code: Mapped[OcrErrorCodeEnum | None] = mapped_column(
        Enum(OcrErrorCodeEnum, native_enum=False)
    )
    # PROCESSING 전환 시 ocr-worker가 자신의 ID를 기록. beat의 워커 생존 확인에 사용
    worker_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
