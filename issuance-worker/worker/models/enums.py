# 이관 출처: doongzi-backend/app/models/enums.py
# issuance-worker에 필요한 enum만 복사
import enum


class KoreanEnum(str, enum.Enum):
    def __new__(cls, value, name_ko):
        obj = str.__new__(cls, value)
        obj._value_ = value
        obj.name_ko = name_ko
        return obj


class DocumentTypeEnum(KoreanEnum):
    REGISTRY = ("REGISTRY", "등기부등본")
    LEDGER = ("LEDGER", "건축물대장")
    CONTRACT = ("CONTRACT", "임대차계약서")


class LedgerTypeEnum(KoreanEnum):
    EXCLUSIVE = ("EXCLUSIVE", "전유부")
    TITLE = ("TITLE", "표제부")
    GENERAL = ("GENERAL", "일반건축물")
    MULTI_FAMILY = ("MULTI_FAMILY", "다가구")
    SUMMARY_TITLE = ("SUMMARY_TITLE", "총괄표제부")
    DORMITORY = ("DORMITORY", "임대형기숙사")


class FileRoleEnum(KoreanEnum):
    PRIMARY = ("PRIMARY", "사용자 제공")
    ANALYSIS = ("ANALYSIS", "내부 분석")


class TaskStatusEnum(KoreanEnum):
    PENDING = ("PENDING", "대기 중")
    PROCESSING = ("PROCESSING", "처리 중")
    SUCCESS = ("SUCCESS", "완료")
    FAILED = ("FAILED", "실패")


class NotificationReferenceTypeEnum(KoreanEnum):
    ISSUANCE = ("ISSUANCE", "문서 발급")


class IssuanceTriggeredByEnum(KoreanEnum):
    AUTO = ("AUTO", "자동 발급")
    MANUAL = ("MANUAL", "수동 발급")
    MANUAL_UPLOAD = ("MANUAL_UPLOAD", "사용자 직접 업로드")


class RegistryChangeStatusEnum(KoreanEnum):
    PENDING = ("PENDING", "변동 확인 대기")
    UNCHANGED = ("UNCHANGED", "변동 없음")
    CHANGED = ("CHANGED", "변동 있음")
    FAILED = ("FAILED", "변동 확인 실패")


class IssuanceErrorCodeEnum(KoreanEnum):
    DUPLICATE_PAYMENT = ("DUPLICATE_PAYMENT", "중복결제")
    INSUFFICIENT_BALANCE = ("INSUFFICIENT_BALANCE", "잔액 부족")
    STALE_PENDING = ("STALE_PENDING", "대기 태스크 시간 초과")
    AUTOMATION_FAILED = ("AUTOMATION_FAILED", "자동 발급 실패")
    UPLOAD_FAILED = ("UPLOAD_FAILED", "파일 업로드 실패")
    SAVE_FAILED = ("SAVE_FAILED", "발급 결과 저장 실패")
    DISPATCH_FAILED = ("DISPATCH_FAILED", "발급 태스크 전송 실패")
    STALE_PROCESSING = ("STALE_PROCESSING", "처리 중 태스크 시간 초과")
    WORKER_DEAD = ("WORKER_DEAD", "워커 사망")
    UNKNOWN = ("UNKNOWN", "알 수 없는 오류")


class OcrErrorCodeEnum(KoreanEnum):
    DISPATCH_FAILED = ("DISPATCH_FAILED", "OCR 태스크 전송 실패")
    OCR_FAILED = ("OCR_FAILED", "OCR 처리 실패")
    SAVE_FAILED = ("SAVE_FAILED", "결과 저장 실패")
    STALE_PENDING = ("STALE_PENDING", "대기 태스크 시간 초과")
    STALE_PROCESSING = ("STALE_PROCESSING", "처리 중 태스크 시간 초과")
    WORKER_DEAD = ("WORKER_DEAD", "워커 사망")
    UNKNOWN = ("UNKNOWN", "알 수 없는 오류")
