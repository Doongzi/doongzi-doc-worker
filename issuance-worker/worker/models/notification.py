# 이관 출처: doongzi-backend/app/models/notification.py
# INSERT 전용 최소 버전 — relationship 제거, 알림 생성에 필요한 컬럼만 포함
import uuid

from sqlalchemy import Boolean, Enum, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin
from .enums import NotificationReferenceTypeEnum


class Notification(Base, TimestampMixin):
    __tablename__ = "notification"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE")
    )
    nest_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("nest.id", ondelete="SET NULL")
    )
    reference_type: Mapped[NotificationReferenceTypeEnum | None] = mapped_column(
        Enum(NotificationReferenceTypeEnum, native_enum=False)
    )
    reference_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str] = mapped_column(String(20))
    message: Mapped[str] = mapped_column(String(100))
    is_read: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )