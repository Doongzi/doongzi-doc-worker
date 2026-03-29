# 이관 출처: doongzi-backend/app/models/nest.py
# Nest 모델만 복사, PropertyType/TypeItemMapping 제외
# relationship 제거: user, statuses, issuance_tasks, files, reports, property_type (FK 컬럼은 유지)
import uuid

from sqlalchemy import ForeignKey, String, Text, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin


class Nest(Base, TimestampMixin):
    __tablename__ = "nest"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE")
    )
    type_id: Mapped[int] = mapped_column(
        ForeignKey("property_type.id", ondelete="RESTRICT")
    )

    address_road: Mapped[str] = mapped_column(String(255))
    address_detail: Mapped[str | None] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(100))
    deposit: Mapped[int | None] = mapped_column()
    rent: Mapped[int | None] = mapped_column()
    memo: Mapped[str | None] = mapped_column(Text)
