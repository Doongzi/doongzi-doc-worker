# 이관 출처: doongzi-backend/app/domains/checklist/tasks.py
# import 경로를 issuance-worker 구조에 맞게 교체
# _get_task_session_factory() → worker.db.get_session_factory()로 교체
"""
체크리스트 문서 발급 Celery task 모음.

등기부등본과 건축물대장 발급 task의 세션 초기화, 상태 전이, 성공/실패 저장을 담당합니다.
"""

import asyncio
import logging
import tempfile
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from celery import Task, shared_task
from sqlalchemy import select

from worker.celery_app import celery_app
from worker.config import get_settings
from worker.db import get_session_factory
from worker.notification import create_and_publish_notification, create_and_publish_notification_sync
from worker.registry_address import build_registry_search_address
from worker.s3 import build_s3_key, upload_file
from worker.alerting import send_discord_alert
from utils.automatic_issuance.registry_issuance import (
    DuplicatePaymentError,
    InsufficientBalanceError,
    MainPageLoadError,
    SimpleIrosBot,
)
from utils.building_ledger.building_ledger_issuance import (
    BuildingLedgerBot,
)
from worker.models.analysis import File
from worker.models.enums import (
    DocumentTypeEnum,
    FileRoleEnum,
    IssuanceErrorCodeEnum,
    LedgerTypeEnum,
    OcrErrorCodeEnum,
    TaskStatusEnum,
)
from worker.models.issuance import IssuanceTask
from worker.models.nest import Nest
from worker.models.ocr import OcrTask

logger = logging.getLogger("issuance.tasks")
REGISTRY_MAIN_PAGE_MAX_ATTEMPTS = 3
REGISTRY_MAIN_PAGE_RETRY_DELAY_SECONDS = 2
LEDGER_PARSE_TASK_NAME = "ledger.parse_building_ledger_pdf"
LEDGER_SCHEMA_VERSION = "building_ledger.v1"
LEDGER_PARSE_DISPATCH_FAILED = "LEDGER_PARSE_DISPATCH_FAILED"


def _parse_task_id(task_id: str | uuid.UUID) -> uuid.UUID:
    """
    Input:
        - task_id (str | uuid.UUID): Celery 경계 또는 내부 로직에서 전달된 발급 작업 ID

    Output:
        - uuid.UUID: 내부 표준 타입으로 정규화한 발급 작업 ID

    Exception:
        - ValueError: UUID 형식이 아닌 문자열이 전달된 경우

    Description:
        - Celery 인자처럼 문자열로 넘어오는 task_id를 내부 처리 전용 UUID로 변환합니다.
    """
    if isinstance(task_id, uuid.UUID):
        return task_id

    return uuid.UUID(task_id)


def _to_ledger_type(value: str | None) -> LedgerTypeEnum | None:
    if value is None:
        logger.warning("Ledger issuance result has no ledger_type")
        return None

    try:
        return LedgerTypeEnum(value)
    except ValueError:
        logger.warning("Unknown ledger_type from ledger issuance result: %s", value)
        return None


class ClassifiedIssuanceTaskError(Exception):
    """에러 코드를 포함해 Celery `on_failure`까지 전달할 발급 task 예외."""

    def __init__(self, error_code: IssuanceErrorCodeEnum, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


async def _set_task_processing(task_id: uuid.UUID) -> tuple[str, str | None, uuid.UUID] | None:
    """
    Input:
        - task_id (uuid.UUID): 상태를 전이할 IssuanceTask ID

    Output:
        - tuple[str, str | None, uuid.UUID] | None: (도로명주소, 상세주소, nest ID), 이미 처리 중이면 None

    Exception:
        - RuntimeError: 대상 IssuanceTask 또는 Nest가 존재하지 않을 때 발생합니다.

    Description:
        - task row를 잠근 뒤 PENDING 상태인 경우에만 PROCESSING으로 변경합니다.
        - 후속 발급 automation에서 사용할 도로명 주소와 nest ID를 함께 반환합니다.
    """
    session_factory = get_session_factory()
    async with session_factory() as session:
        result = await session.execute(
            select(IssuanceTask).where(IssuanceTask.id == task_id).with_for_update()
        )
        issuance_task = result.scalar_one_or_none()
        if issuance_task is None:
            raise RuntimeError(f"IssuanceTask not found: {task_id}")

        if issuance_task.status != TaskStatusEnum.PENDING:
            logger.info(
                "Skipping issuance task transition: issuance_task_id=%s, status=%s",
                task_id,
                issuance_task.status,
            )
            return None

        nest = await session.get(Nest, issuance_task.nest_id)
        if nest is None:
            raise RuntimeError(f"Nest not found: {issuance_task.nest_id}")

        issuance_task.status = TaskStatusEnum.PROCESSING
        issuance_task.worker_id = get_settings().WORKER_ID
        await session.commit()

        return nest.address_road, nest.address_detail, issuance_task.nest_id


async def _save_success(
    task_id: uuid.UUID,
    nest_id: uuid.UUID,
    doc_type: DocumentTypeEnum,
    s3_key: str,
    ledger_type: LedgerTypeEnum | None = None,
    file_role: FileRoleEnum = FileRoleEnum.PRIMARY,
) -> uuid.UUID:
    """
    Input:
        - task_id (uuid.UUID): 성공 처리할 IssuanceTask ID
        - nest_id (uuid.UUID): 발급 파일이 연결될 Nest ID
        - doc_type (DocumentTypeEnum): 저장할 문서 유형
        - s3_key (str): 업로드 완료된 S3 객체 키
        - ledger_type (LedgerTypeEnum | None): 건축물대장 세부 유형
        - file_role (FileRoleEnum): 사용자 제공/내부 분석 파일 구분

    Output:
        - uuid.UUID: 생성 또는 갱신된 File 레코드의 ID

    Exception:
        - 없음

    Description:
        - File 레코드를 생성한 뒤 IssuanceTask 상태를 SUCCESS로 변경합니다.
        - 생성된 File ID를 IssuanceTask.file_id에 연결합니다.
    """
    if doc_type != DocumentTypeEnum.LEDGER:
        ledger_type = None

    session_factory = get_session_factory()
    async with session_factory() as session:
        if doc_type == DocumentTypeEnum.LEDGER:
            # nest 생성 시 만들어진 기존 File (s3_url=NULL) 찾아서 UPDATE
            existing_result = await session.execute(
                select(File)
                .where(
                    File.nest_id == nest_id,
                    File.document_type == DocumentTypeEnum.LEDGER,
                    File.s3_url.is_(None),
                    File.file_role == FileRoleEnum.PRIMARY,
                )
                .order_by(File.created_at.desc())
                .limit(1)
            )
            file_record = existing_result.scalar_one_or_none()
            if file_record:
                file_record.s3_url = s3_key
                file_record.ledger_type = ledger_type
                file_record.file_role = file_role
            else:
                file_record = File(
                    nest_id=nest_id,
                    document_type=doc_type,
                    ledger_type=ledger_type,
                    file_role=file_role,
                    s3_url=s3_key,
                )
                session.add(file_record)
                await session.flush()
        else:
            file_record = File(
                nest_id=nest_id,
                document_type=doc_type,
                ledger_type=ledger_type,
                file_role=file_role,
                s3_url=s3_key,
            )
            session.add(file_record)
            await session.flush()

        result = await session.execute(
            select(IssuanceTask).where(IssuanceTask.id == task_id)
        )
        issuance_task = result.scalar_one()
        issuance_task.status = TaskStatusEnum.SUCCESS
        issuance_task.file_id = file_record.id
        issuance_task.issued_at = datetime.now(timezone.utc)

        await session.commit()

    return file_record.id


async def _create_ocr_task(
    nest_id: uuid.UUID,
    file_id: uuid.UUID,
) -> uuid.UUID:
    """
    Input:
        - nest_id (uuid.UUID): OCR 대상 파일이 속한 Nest ID
        - file_id (uuid.UUID): OCR 대상 File ID

    Output:
        - uuid.UUID: 생성된 OcrTask ID

    Exception:
        - 없음 (호출부에서 처리)

    Description:
        - OcrTask 레코드를 PENDING 상태로 먼저 생성해 OCR 워커 추적 기준 ID를 확보합니다.
        - 실제 상태 갱신은 ocr_task_id 기준으로 수행됩니다.
    """
    session_factory = get_session_factory()
    async with session_factory() as session:
        ocr_task = OcrTask(
            nest_id=nest_id,
            file_id=file_id,
        )
        session.add(ocr_task)
        await session.flush()
        ocr_task_id = ocr_task.id
        await session.commit()

    logger.info(
        "OcrTask created: ocr_task_id=%s, file_id=%s",
        ocr_task_id,
        file_id,
    )
    return ocr_task_id


async def _mark_ocr_task_dispatch_failed(ocr_task_id: uuid.UUID) -> None:
    """
    Input:
        - ocr_task_id (uuid.UUID): dispatch 실패로 마감할 OcrTask ID

    Output:
        - None

    Exception:
        - 없음 (호출부에서 처리)

    Description:
        - OCR dispatch 실패 시 기존 OcrTask row를 FAILED + DISPATCH_FAILED로 마감합니다.
        - row가 없으면 경고 로그만 남기고 종료합니다.
    """
    session_factory = get_session_factory()
    async with session_factory() as session:
        result = await session.execute(select(OcrTask).where(OcrTask.id == ocr_task_id))
        ocr_task = result.scalar_one_or_none()
        if ocr_task is None:
            logger.warning(
                "OcrTask dispatch failure mark skipped: ocr_task_id=%s",
                ocr_task_id,
            )
            return

        ocr_task.status = TaskStatusEnum.FAILED
        ocr_task.error_code = OcrErrorCodeEnum.DISPATCH_FAILED
        await session.commit()

    logger.info(
        "OcrTask dispatch failure recorded: ocr_task_id=%s",
        ocr_task_id,
    )


def _ledger_type_value(ledger_type: LedgerTypeEnum | None) -> str | None:
    return ledger_type.value if ledger_type is not None else None


def _ledger_parse_marker_payload(
    *,
    file_id: uuid.UUID,
    ledger_type: LedgerTypeEnum | None,
    status: str,
    warnings: list[str] | None = None,
    error_code: str | None = None,
) -> dict[str, Any]:
    parse_quality: dict[str, Any] = {
        "status": status,
        "warnings": warnings or [],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if error_code is not None:
        parse_quality["error_code"] = error_code

    return {
        "schema_version": LEDGER_SCHEMA_VERSION,
        "document": {
            "document_type": DocumentTypeEnum.LEDGER.value,
            "ledger_type": _ledger_type_value(ledger_type),
            "detected_ledger_type": None,
            "source_file_id": str(file_id),
        },
        "parse_quality": parse_quality,
    }


async def _update_file_parse_marker(file_id: uuid.UUID, payload: dict[str, Any]) -> None:
    session_factory = get_session_factory()
    async with session_factory() as session:
        result = await session.execute(select(File).where(File.id == file_id))
        file_record = result.scalar_one_or_none()
        if file_record is None:
            logger.warning(
                "File not found for ledger parse marker update: file_id=%s",
                file_id,
            )
            return
        file_record.ocr_text = payload
        await session.commit()

    logger.info(
        "Ledger parse marker updated: file_id=%s, status=%s",
        file_id,
        payload.get("parse_quality", {}).get("status"),
    )


async def _dispatch_ledger_parse_task(
    *,
    nest_id: uuid.UUID,
    file_id: uuid.UUID,
    s3_key: str,
    ledger_type: LedgerTypeEnum | None,
    address_road: str,
    address_detail: str | None,
) -> None:
    pending_payload = _ledger_parse_marker_payload(
        file_id=file_id,
        ledger_type=ledger_type,
        status="PENDING",
    )
    try:
        await _update_file_parse_marker(file_id, pending_payload)
    except Exception:
        logger.exception("Ledger parse pending marker update failed: file_id=%s", file_id)

    try:
        celery_result = celery_app.send_task(
            LEDGER_PARSE_TASK_NAME,
            kwargs={
                "file_id": str(file_id),
                "s3_key": s3_key,
                "nest_id": str(nest_id),
                "ledger_type": _ledger_type_value(ledger_type),
                "address_road": address_road,
                "address_detail": address_detail,
            },
            queue="ledger_parse",
        )
        logger.info(
            "Ledger parse task queued: file_id=%s, s3_key=%s, celery_task_id=%s",
            file_id,
            s3_key,
            celery_result.id,
        )
    except Exception:
        logger.exception(
            "Ledger parse task dispatch failed: file_id=%s, s3_key=%s",
            file_id,
            s3_key,
        )
        failed_payload = _ledger_parse_marker_payload(
            file_id=file_id,
            ledger_type=ledger_type,
            status="FAILED",
            warnings=[LEDGER_PARSE_DISPATCH_FAILED],
            error_code=LEDGER_PARSE_DISPATCH_FAILED,
        )
        try:
            await _update_file_parse_marker(file_id, failed_payload)
        except Exception:
            logger.exception(
                "Ledger parse failed marker update failed: file_id=%s",
                file_id,
            )


async def _save_failure(task_id: uuid.UUID, error_code: IssuanceErrorCodeEnum) -> None:
    """
    Input:
        - task_id (uuid.UUID): 실패 처리할 IssuanceTask ID
        - error_code (IssuanceErrorCodeEnum): 저장할 발급 실패 코드

    Output:
        - None

    Exception:
        - 없음

    Description:
        - 대상 task가 존재할 때만 FAILED 상태와 에러 코드를 반영합니다.
        - 이미 삭제되었거나 조회되지 않으면 조용히 종료합니다.
    """
    session_factory = get_session_factory()
    async with session_factory() as session:
        result = await session.execute(
            select(IssuanceTask).where(IssuanceTask.id == task_id)
        )
        issuance_task = result.scalar_one_or_none()
        if issuance_task is None:
            return

        issuance_task.status = TaskStatusEnum.FAILED
        issuance_task.error_code = error_code
        await session.commit()


async def _mark_failure(task_id: uuid.UUID, error_code: IssuanceErrorCodeEnum) -> None:
    """
    Input:
        - task_id (uuid.UUID): 실패 상태를 저장할 IssuanceTask ID
        - error_code (IssuanceErrorCodeEnum): 저장할 발급 실패 코드

    Output:
        - None

    Exception:
        - ClassifiedIssuanceTaskError: 실패 상태 저장 자체가 실패한 경우

    Description:
        - 먼저 `_save_failure()`로 FAILED 상태와 에러 코드를 저장합니다.
        - 저장 과정이 실패하면 Celery `on_failure`까지 전달할 분류 예외로 감싸 다시 발생시킵니다.
    """
    try:
        await _save_failure(task_id, error_code)
    except Exception as exc:
        logger.exception(
            "Issuance failure persistence failed: issuance_task_id=%s, error_code=%s",
            task_id,
            error_code,
        )
        raise ClassifiedIssuanceTaskError(
            error_code,
            f"Failed to persist issuance failure for {task_id}",
        ) from exc


def _resolve_error_code(exc: Exception) -> IssuanceErrorCodeEnum:
    """예외 객체를 발급 실패 코드로 변환합니다."""
    if isinstance(exc, ClassifiedIssuanceTaskError):
        return exc.error_code
    if isinstance(exc, DuplicatePaymentError):
        return IssuanceErrorCodeEnum.DUPLICATE_PAYMENT
    if isinstance(exc, InsufficientBalanceError):
        return IssuanceErrorCodeEnum.INSUFFICIENT_BALANCE
    return IssuanceErrorCodeEnum.UNKNOWN


def _quit_bot_safely(
    bot: SimpleIrosBot | BuildingLedgerBot, task_id: uuid.UUID
) -> None:
    """bot 정리 중 예외가 나도 로깅만 남기고 종료합니다."""
    try:
        bot.quit()
    except Exception:
        logger.exception("Bot cleanup failed: issuance_task_id=%s", task_id)


def _run_registry_automation_with_retry(
    issuance_task_id: uuid.UUID,
    search_address: str,
    tmp_dir: str,
) -> tuple[SimpleIrosBot, str | None]:
    """Retry only the initial IROS main-page load at the task layer."""
    last_exc: Exception | None = None

    for attempt in range(1, REGISTRY_MAIN_PAGE_MAX_ATTEMPTS + 1):
        bot: SimpleIrosBot | None = None
        try:
            logger.info(
                "Registry main page attempt started: issuance_task_id=%s, attempt=%s/%s",
                issuance_task_id,
                attempt,
                REGISTRY_MAIN_PAGE_MAX_ATTEMPTS,
            )
            bot = SimpleIrosBot(headless=True, download_dir=tmp_dir)
            pdf_path = bot.run(search_address)
            return bot, pdf_path
        except MainPageLoadError as exc:
            last_exc = exc
            logger.warning(
                "Registry main page load failed: issuance_task_id=%s, attempt=%s/%s, error=%s",
                issuance_task_id,
                attempt,
                REGISTRY_MAIN_PAGE_MAX_ATTEMPTS,
                exc,
            )
            if bot is not None:
                _quit_bot_safely(bot, issuance_task_id)
            if attempt >= REGISTRY_MAIN_PAGE_MAX_ATTEMPTS:
                raise
            time.sleep(REGISTRY_MAIN_PAGE_RETRY_DELAY_SECONDS)
        except Exception:
            if bot is not None:
                _quit_bot_safely(bot, issuance_task_id)
            raise

    raise RuntimeError(
        f"Registry main page retry exhausted for issuance_task_id={issuance_task_id}"
    ) from last_exc


class AnalysisTask(Task):
    """
    발급 task 공통 실패 후처리를 제공하는 Celery Task 베이스 클래스.
    """

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        """
        Input:
            - exc (Exception): Celery가 전달한 원본 예외 객체
            - task_id (str): Celery task ID
            - args (tuple): task 호출 위치 인자
            - kwargs (dict): task 호출 키워드 인자
            - einfo (ExceptionInfo): Celery 예외 컨텍스트

        Output:
            - None

        Exception:
            - 없음

        Description:
            - positional/keyword 인자에서 issuance_task_id를 추출해 실패 상태 저장에 사용합니다.
            - 예외 객체에 error_code가 있으면 해당 값을, 없으면 UNKNOWN을 사용합니다.
            - 후처리 자체가 실패해도 원래 예외 흐름을 가리지 않도록 로깅만 남기고 종료합니다.
        """
        raw_id = kwargs.get("issuance_task_id") or (args[0] if args else None)
        if not raw_id:
            return

        try:
            parsed_id = _parse_task_id(raw_id)
        except Exception:
            logger.exception(
                "Issuance task on_failure: failed to parse issuance_task_id: raw_id=%s",
                raw_id,
            )
            return

        try:
            asyncio.run(_save_failure(parsed_id, _resolve_error_code(exc)))
        except Exception:
            logger.exception(
                "Issuance task on_failure handling failed: issuance_task_id=%s",
                parsed_id,
            )

        create_and_publish_notification_sync(parsed_id, TaskStatusEnum.FAILED)


async def _issue_registry_task_async(issuance_task_id: uuid.UUID) -> None:
    """
    Input:
        - issuance_task_id (uuid.UUID): 발급할 IssuanceTask ID

    Output:
        - None

    Exception:
        - DuplicatePaymentError: 중복 결제가 감지되면 별도 에러 코드로 처리합니다.

    Description:
        - task를 PROCESSING으로 전이한 뒤 등기부등본 발급 bot으로 PDF를 내려받습니다.
        - PDF 업로드 성공 시 SUCCESS로 저장하고, 실패 시 적절한 에러 코드로 FAILED 처리합니다.
    """
    logger.info("Registry issuance task started: issuance_task_id=%s", issuance_task_id)

    processing_context = await _set_task_processing(issuance_task_id)
    if processing_context is None:
        return

    address_road, address_detail, nest_uuid = processing_context
    search_address = build_registry_search_address(address_road, address_detail)
    logger.info(
        "Registry search address normalized: issuance_task_id=%s, address_road=%s, address_detail=%s, search_address=%s",
        issuance_task_id,
        address_road,
        address_detail,
        search_address,
    )

    with tempfile.TemporaryDirectory() as tmp_dir:
        bot: SimpleIrosBot | None = None

        try:
            try:
                bot, pdf_path = _run_registry_automation_with_retry(
                    issuance_task_id=issuance_task_id,
                    search_address=search_address,
                    tmp_dir=tmp_dir,
                )
            except DuplicatePaymentError:
                logger.warning(
                    "Duplicate payment detected: issuance_task_id=%s",
                    issuance_task_id,
                )
                await _mark_failure(
                    issuance_task_id, IssuanceErrorCodeEnum.DUPLICATE_PAYMENT
                )
                await create_and_publish_notification(issuance_task_id, TaskStatusEnum.FAILED)
                return
            except InsufficientBalanceError as exc:
                logger.error(
                    "IROS insufficient balance: issuance_task_id=%s, error=%s",
                    issuance_task_id,
                    exc,
                )
                await _mark_failure(
                    issuance_task_id, IssuanceErrorCodeEnum.INSUFFICIENT_BALANCE
                )
                send_discord_alert(
                    title="IROS 선불 잔액 부족",
                    description=f"IROS(등기부등본) 자동 발급 중 `잔액 부족`이 감지되었습니다. 즉시 충전이 필요합니다.\n\n**에러 내용:** {exc}",
                    level="critical",
                    fields={
                        "issuance_task_id": str(issuance_task_id),
                        "worker_id": get_settings().WORKER_ID,
                    },
                )
                await create_and_publish_notification(issuance_task_id, TaskStatusEnum.FAILED)
                return
            except Exception:
                logger.exception(
                    "Registry issuance automation failed: issuance_task_id=%s",
                    issuance_task_id,
                )
                await _mark_failure(
                    issuance_task_id, IssuanceErrorCodeEnum.AUTOMATION_FAILED
                )
                await create_and_publish_notification(issuance_task_id, TaskStatusEnum.FAILED)
                return

            if not pdf_path:
                logger.error(
                    "Registry issuance failed with empty pdf_path: issuance_task_id=%s",
                    issuance_task_id,
                )
                await _mark_failure(
                    issuance_task_id, IssuanceErrorCodeEnum.AUTOMATION_FAILED
                )
                await create_and_publish_notification(issuance_task_id, TaskStatusEnum.FAILED)
                return

            s3_key = build_s3_key(nest_uuid, "registry", bot.timestamp)
            try:
                upload_file(pdf_path, s3_key)
            except Exception:
                logger.exception(
                    "Registry issuance upload failed: issuance_task_id=%s, s3_key=%s",
                    issuance_task_id,
                    s3_key,
                )
                await _mark_failure(
                    issuance_task_id, IssuanceErrorCodeEnum.UPLOAD_FAILED
                )
                await create_and_publish_notification(issuance_task_id, TaskStatusEnum.FAILED)
                return

            try:
                file_id = await _save_success(
                    issuance_task_id,
                    nest_uuid,
                    DocumentTypeEnum.REGISTRY,
                    s3_key,
                )
            except Exception:
                logger.exception(
                    "Registry issuance persistence failed: issuance_task_id=%s, s3_key=%s",
                    issuance_task_id,
                    s3_key,
                )
                await _mark_failure(issuance_task_id, IssuanceErrorCodeEnum.SAVE_FAILED)
                await create_and_publish_notification(issuance_task_id, TaskStatusEnum.FAILED)
                return

            logger.info(
                "Registry issuance succeeded: issuance_task_id=%s, s3_key=%s",
                issuance_task_id,
                s3_key,
            )
            # 등기부등본은 OCR 완료 후 알림 발송 (OCR worker에서 처리)

            try:
                ocr_task_id = await _create_ocr_task(nest_uuid, file_id)
            except Exception:
                logger.exception(
                    "OcrTask creation failed: issuance_task_id=%s, file_id=%s",
                    issuance_task_id,
                    file_id,
                )
                # OCR 추적 row 없이 dispatch하지 않고, 발급 자체는 성공했으므로 성공 알림만 보냄
                await create_and_publish_notification(issuance_task_id, TaskStatusEnum.SUCCESS)
                return

            try:
                celery_result = celery_app.send_task(
                    "ocr.process_registry_document",
                    kwargs={
                        "file_id": str(file_id),
                        "s3_key": s3_key,
                        "ocr_task_id": str(ocr_task_id),
                    },
                    queue="ocr",
                )
                logger.info(
                    "OCR task queued: issuance_task_id=%s, ocr_task_id=%s, file_id=%s, s3_key=%s, celery_task_id=%s",
                    issuance_task_id,
                    ocr_task_id,
                    file_id,
                    s3_key,
                    celery_result.id,
                )
            except Exception:
                logger.exception(
                    "OCR task dispatch failed: issuance_task_id=%s, ocr_task_id=%s, file_id=%s",
                    issuance_task_id,
                    ocr_task_id,
                    file_id,
                )
                try:
                    await _mark_ocr_task_dispatch_failed(ocr_task_id)
                except Exception:
                    logger.exception(
                        "OcrTask dispatch failure persistence failed: ocr_task_id=%s",
                        ocr_task_id,
                    )
                # 발급 자체는 성공했으므로 사용자에게는 성공으로 안내
                await create_and_publish_notification(issuance_task_id, TaskStatusEnum.SUCCESS)
                return
        finally:
            if bot is not None:
                _quit_bot_safely(bot, issuance_task_id)


async def _issue_ledger_task_async(issuance_task_id: uuid.UUID) -> None:
    """
    Input:
        - issuance_task_id (uuid.UUID): 발급할 IssuanceTask ID

    Output:
        - None

    Exception:
        - 없음

    Description:
        - task를 PROCESSING으로 전이한 뒤 건축물대장 발급 bot으로 PDF를 생성합니다.
        - 결과 PDF를 S3에 업로드하고 성공/실패 상태를 IssuanceTask에 반영합니다.
    """
    logger.info("Ledger issuance task started: issuance_task_id=%s", issuance_task_id)

    processing_context = await _set_task_processing(issuance_task_id)
    if processing_context is None:
        return

    address_road, address_detail, nest_uuid = processing_context
    # 건축물대장은 건물 단위 → 도로명 주소만 사용
    address = address_road

    with tempfile.TemporaryDirectory() as tmp_dir:
        try:
            bot = BuildingLedgerBot(headless=True, pdf_dir=tmp_dir)
        except Exception:
            logger.exception(
                "Ledger issuance bot initialization failed: issuance_task_id=%s",
                issuance_task_id,
            )
            await _mark_failure(
                issuance_task_id, IssuanceErrorCodeEnum.AUTOMATION_FAILED
            )
            await create_and_publish_notification(issuance_task_id, TaskStatusEnum.FAILED)
            return

        try:
            try:
                issue_result = bot.run(address, address_detail=address_detail)
            except Exception:
                logger.exception(
                    "Ledger issuance automation failed: issuance_task_id=%s",
                    issuance_task_id,
                )
                await _mark_failure(
                    issuance_task_id, IssuanceErrorCodeEnum.AUTOMATION_FAILED
                )
                await create_and_publish_notification(issuance_task_id, TaskStatusEnum.FAILED)
                return

            if not issue_result:
                logger.error(
                    "Ledger issuance failed with empty result: issuance_task_id=%s",
                    issuance_task_id,
                )
                await _mark_failure(
                    issuance_task_id, IssuanceErrorCodeEnum.AUTOMATION_FAILED
                )
                await create_and_publish_notification(issuance_task_id, TaskStatusEnum.FAILED)
                return

            pdf_path = issue_result.pdf_path
            ledger_type = _to_ledger_type(issue_result.ledger_type)
            s3_key = build_s3_key(nest_uuid, "ledger", bot.timestamp)
            try:
                upload_file(pdf_path, s3_key)
            except Exception:
                logger.exception(
                    "Ledger issuance upload failed: issuance_task_id=%s, s3_key=%s",
                    issuance_task_id,
                    s3_key,
                )
                await _mark_failure(
                    issuance_task_id, IssuanceErrorCodeEnum.UPLOAD_FAILED
                )
                await create_and_publish_notification(issuance_task_id, TaskStatusEnum.FAILED)
                return

            try:
                file_id = await _save_success(
                    issuance_task_id,
                    nest_uuid,
                    DocumentTypeEnum.LEDGER,
                    s3_key,
                    ledger_type=ledger_type,
                    file_role=FileRoleEnum.PRIMARY,
                )
            except Exception:
                logger.exception(
                    "Ledger issuance persistence failed: issuance_task_id=%s, s3_key=%s",
                    issuance_task_id,
                    s3_key,
                )
                await _mark_failure(issuance_task_id, IssuanceErrorCodeEnum.SAVE_FAILED)
                await create_and_publish_notification(issuance_task_id, TaskStatusEnum.FAILED)
                return

            logger.info(
                "Ledger issuance succeeded: issuance_task_id=%s, s3_key=%s, "
                "ledger_type=%s, selected_tab=%s, selected_reason=%s",
                issuance_task_id,
                s3_key,
                ledger_type,
                issue_result.selected_tab_name,
                issue_result.selected_reason,
            )

            await _dispatch_ledger_parse_task(
                nest_id=nest_uuid,
                file_id=file_id,
                s3_key=s3_key,
                ledger_type=ledger_type,
                address_road=address_road,
                address_detail=address_detail,
            )

            await create_and_publish_notification(issuance_task_id, TaskStatusEnum.SUCCESS)
        finally:
            _quit_bot_safely(bot, issuance_task_id)


@shared_task(
    bind=True,
    base=AnalysisTask,
    name="issuance.issue_registry_task",
)
def issue_registry_task(self, issuance_task_id: str) -> None:
    """
    Input:
        - self (AnalysisTask): 현재 Celery task 인스턴스
        - issuance_task_id (str): 발급할 IssuanceTask ID 문자열

    Output:
        - None

    Exception:
        - 없음

    Description:
        - Celery의 동기 task entrypoint에서 `asyncio.run()`으로 async 발급 로직을 실행합니다.
    """
    asyncio.run(_issue_registry_task_async(_parse_task_id(issuance_task_id)))


@shared_task(
    bind=True,
    base=AnalysisTask,
    name="issuance.issue_ledger_task",
)
def issue_ledger_task(self, issuance_task_id: str) -> None:
    """
    Input:
        - self (AnalysisTask): 현재 Celery task 인스턴스
        - issuance_task_id (str): 발급할 IssuanceTask ID 문자열

    Output:
        - None

    Exception:
        - 없음

    Description:
        - Celery의 동기 task entrypoint에서 `asyncio.run()`으로 async 발급 로직을 실행합니다.
    """
    asyncio.run(_issue_ledger_task_async(_parse_task_id(issuance_task_id)))
