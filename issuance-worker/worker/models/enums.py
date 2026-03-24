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


class TaskStatusEnum(KoreanEnum):
    PENDING = ("PENDING", "대기 중")
    PROCESSING = ("PROCESSING", "처리 중")
    SUCCESS = ("SUCCESS", "완료")
    FAILED = ("FAILED", "실패")


class IssuanceErrorCodeEnum(KoreanEnum):
    DUPLICATE_PAYMENT = ("DUPLICATE_PAYMENT", "중복결제")
    STALE_PENDING = ("STALE_PENDING", "대기 태스크 시간 초과")
    AUTOMATION_FAILED = ("AUTOMATION_FAILED", "자동 발급 실패")
    UPLOAD_FAILED = ("UPLOAD_FAILED", "파일 업로드 실패")
    SAVE_FAILED = ("SAVE_FAILED", "발급 결과 저장 실패")
    DISPATCH_FAILED = ("DISPATCH_FAILED", "발급 태스크 전송 실패")
    UNKNOWN = ("UNKNOWN", "알 수 없는 오류")
