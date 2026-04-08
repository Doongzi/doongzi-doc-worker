# 이관 출처: doongzi-backend/app/models/nest.py
# Nest 모델만 복사, PropertyType/TypeItemMapping 제외
# relationship 제거: user, statuses, issuance_tasks, files, reports, property_type (FK 컬럼은 유지)
import uuid

from sqlalchemy import Boolean, Float, String, Text, text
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
    # FK constraint는 DB에 존재하지만 worker에 User/PropertyType 모델이 없으므로 일반 컬럼으로 선언
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    type_id: Mapped[int] = mapped_column()

    address_road: Mapped[str] = mapped_column(String(255))
    address_detail: Mapped[str | None] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(100))
    contract_type: Mapped[str] = mapped_column(String(20))
    deposit: Mapped[int] = mapped_column()
    rent: Mapped[int] = mapped_column()
    exclusive_area: Mapped[float | None] = mapped_column(Float)
    is_violation_building: Mapped[bool | None] = mapped_column(Boolean, default=None)
    memo: Mapped[str | None] = mapped_column(Text)
