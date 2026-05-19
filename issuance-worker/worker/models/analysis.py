# 이관 출처: doongzi-backend/app/models/analysis.py
# File 모델만 복사, LLMReport 제외
# relationship 제거: nest, issuance_tasks, reports (FK 컬럼은 유지)
import uuid
from typing import Any

from sqlalchemy import Enum, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin
from .enums import DocumentTypeEnum, FileRoleEnum, LedgerTypeEnum


class File(Base, TimestampMixin):
    __tablename__ = "file"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    nest_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("nest.id", ondelete="SET NULL")
    )

    document_type: Mapped[DocumentTypeEnum] = mapped_column(
        Enum(DocumentTypeEnum, native_enum=False)
    )
    ledger_type: Mapped[LedgerTypeEnum | None] = mapped_column(
        Enum(LedgerTypeEnum, native_enum=False, length=20),
        nullable=True,
    )
    file_role: Mapped[FileRoleEnum] = mapped_column(
        Enum(FileRoleEnum, native_enum=False, length=20),
        default=FileRoleEnum.PRIMARY,
        server_default=FileRoleEnum.PRIMARY.value,
        nullable=False,
    )
    s3_url: Mapped[str | None] = mapped_column(String(255))
    ocr_text: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class LLMReport(Base, TimestampMixin):
    __tablename__ = "llm_report"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    nest_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("nest.id", ondelete="SET NULL")
    )
    file_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("file.id", ondelete="SET NULL")
    )

    output_report: Mapped[dict[str, Any]] = mapped_column(JSONB)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ai_model: Mapped[str] = mapped_column(String(50))
