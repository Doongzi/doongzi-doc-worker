"""발급 worker용 알림 생성 및 Redis pub/sub 발행 헬퍼."""
import asyncio
import json
import logging
import uuid

from redis import Redis as SyncRedis
from sqlalchemy import select

from worker.config import get_settings
from worker.db import get_session_factory
from worker.models.enums import DocumentTypeEnum, NotificationReferenceTypeEnum, TaskStatusEnum
from worker.models.issuance import IssuanceTask
from worker.models.nest import Nest
from worker.models.notification import Notification

logger = logging.getLogger("issuance.notification")

_NOTIFICATION_TEXT: dict[tuple[DocumentTypeEnum, TaskStatusEnum], tuple[str, str]] = {
    (DocumentTypeEnum.REGISTRY, TaskStatusEnum.SUCCESS): (
        "등기부등본 발급 완료",
        "등기부등본이 성공적으로 발급되었습니다.",
    ),
    (DocumentTypeEnum.REGISTRY, TaskStatusEnum.FAILED): (
        "등기부등본 발급 실패",
        "등기부등본 발급 중 오류가 발생했습니다.",
    ),
    (DocumentTypeEnum.LEDGER, TaskStatusEnum.SUCCESS): (
        "건축물대장 발급 완료",
        "건축물대장이 성공적으로 발급되었습니다.",
    ),
    (DocumentTypeEnum.LEDGER, TaskStatusEnum.FAILED): (
        "건축물대장 발급 실패",
        "건축물대장 발급 중 오류가 발생했습니다.",
    ),
}


def _get_pubsub_sync_client() -> SyncRedis:
    settings = get_settings()
    return SyncRedis.from_url(settings.REDIS_PUBSUB_URL, decode_responses=True)


def _publish_notification(user_id: uuid.UUID, payload: dict) -> None:
    client = None
    try:
        client = _get_pubsub_sync_client()
        channel = f"notify:user:{user_id}"
        client.publish(channel, json.dumps(payload, default=str))
        logger.info("Notification publish completed: channel=%s", channel)
    except Exception:
        logger.exception("Notification publish failed: user_id=%s", user_id)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                logger.exception("Redis client close failed: user_id=%s", user_id)


def _build_issuance_payload(issuance_task: IssuanceTask) -> dict:
    return {
        "task_id": str(issuance_task.id),
        "document_type": issuance_task.document_type,
        "status": issuance_task.status,
        "error_code": issuance_task.error_code,
        "source_status_id": (
            str(issuance_task.source_status_id)
            if issuance_task.source_status_id is not None
            else None
        ),
        "source_item_key": issuance_task.source_item_key,
        "change_status": issuance_task.change_status,
    }


async def _create_and_publish_async(
    issuance_task_id: uuid.UUID,
    status: TaskStatusEnum,
) -> None:
    session_factory = get_session_factory()
    try:
        async with session_factory() as session:
            task_result = await session.execute(
                select(IssuanceTask).where(IssuanceTask.id == issuance_task_id)
            )
            issuance_task = task_result.scalar_one_or_none()
            if issuance_task is None:
                logger.warning(
                    "Notification skipped: issuance task not found. issuance_task_id=%s",
                    issuance_task_id,
                )
                return

            # Skip hidden automatic issuance tasks until the user explicitly requests them.
            if issuance_task.visible_to_user_at is None:
                logger.info(
                    "Notification skipped: task not visible to user. issuance_task_id=%s, status=%s",
                    issuance_task_id,
                    status,
                )
                return

            nest = await session.get(Nest, issuance_task.nest_id)
            if nest is None:
                logger.warning(
                    "Notification skipped: nest not found. nest_id=%s",
                    issuance_task.nest_id,
                )
                return

            title, message = _NOTIFICATION_TEXT.get(
                (issuance_task.document_type, status),
                ("발급 처리 알림", "발급 처리 결과가 업데이트되었습니다."),
            )

            notification = Notification(
                user_id=nest.user_id,
                nest_id=nest.id,
                reference_type=NotificationReferenceTypeEnum.ISSUANCE,
                reference_id=issuance_task_id,
                title=title,
                message=message,
            )
            session.add(notification)
            await session.commit()
            await session.refresh(notification)

        logger.info(
            "Notification created: notification_id=%s, user_id=%s",
            notification.id,
            nest.user_id,
        )

        payload = {
            "id": str(notification.id),
            "user_id": str(notification.user_id),
            "nest_id": str(notification.nest_id),
            "reference_type": notification.reference_type,
            "reference_id": str(notification.reference_id),
            "title": notification.title,
            "message": notification.message,
            "is_read": notification.is_read,
            "created_at": notification.created_at.isoformat(),
            "issuance": _build_issuance_payload(issuance_task),
        }
        _publish_notification(nest.user_id, payload)

    except Exception:
        logger.exception(
            "Notification creation failed: issuance_task_id=%s, status=%s",
            issuance_task_id,
            status,
        )


async def create_and_publish_notification(
    issuance_task_id: uuid.UUID,
    status: TaskStatusEnum,
) -> None:
    try:
        await _create_and_publish_async(issuance_task_id, status)
    except Exception:
        logger.exception(
            "create_and_publish_notification failed: issuance_task_id=%s",
            issuance_task_id,
        )


def create_and_publish_notification_sync(
    issuance_task_id: uuid.UUID,
    status: TaskStatusEnum,
) -> None:
    try:
        asyncio.run(_create_and_publish_async(issuance_task_id, status))
    except Exception:
        logger.exception(
            "create_and_publish_notification_sync failed: issuance_task_id=%s",
            issuance_task_id,
        )
