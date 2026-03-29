# 이관 출처: doongzi-backend/app/core/s3.py
# 원본에서 issuance에 필요한 함수만 이관 (build_s3_key, upload_file)
"""AWS S3 클라이언트 및 파일 관련 유틸리티.

S3 오브젝트 키 규칙:
    issuance/{doc_type}/{nest_id}/{YYYYMMDD_HHmmss}.pdf

    예시:
        issuance/registry/550e8400-e29b-41d4-a716-446655440000/20260308_222556.pdf
        issuance/ledger/550e8400-e29b-41d4-a716-446655440000/20260308_222556.pdf

    - 버킷명(S3_BUCKET_NAME)이 환경(local/dev/prod)을 구분하므로 키에 환경 prefix 불필요
    - 오브젝트는 비공개(private). 클라이언트에 전달 시 pre-signed URL 생성
    - DB(File.s3_url)에는 키를 저장 (pre-signed URL은 만료되므로 저장 부적합)
"""

import logging
import uuid

import boto3
from botocore.client import BaseClient
from botocore.exceptions import BotoCoreError, ClientError

from worker.config import get_settings

logger = logging.getLogger("issuance.s3")


def _get_client() -> BaseClient:
    """
    boto3 S3 클라이언트를 생성하여 반환합니다.

    Input:
        없음

    Output:
        boto3.client: S3 클라이언트 인스턴스

    Exception:
        없음

    Description:
        - local 환경에서는 AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY를 명시적으로 주입합니다.
        - dev/prod 환경에서는 IAM 자격증명 파일 또는 환경변수로 인증합니다.
    """
    settings = get_settings()

    if settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY:
        return boto3.client(
            "s3",
            region_name=settings.AWS_REGION,
            aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
            aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        )

    return boto3.client("s3", region_name=settings.AWS_REGION)


def build_s3_key(nest_id: uuid.UUID, doc_type: str, timestamp: str) -> str:
    """
    S3 오브젝트 키를 생성합니다.

    Input:
        nest_id (uuid.UUID): 둥지 ID
        doc_type (str): 문서 종류 ("registry" | "ledger" | "contract")
        timestamp (str): "YYYYMMDD_HHmmss" 형식 타임스탬프

    Output:
        str: S3 오브젝트 키
             예: "issuance/registry/550e8400-.../20260308_222556.pdf"

    Exception:
        없음
    """
    return f"issuance/{doc_type}/{nest_id}/{timestamp}.pdf"


def upload_file(local_path: str, s3_key: str) -> None:
    """
    로컬 파일을 S3에 업로드합니다.

    Input:
        local_path (str): 업로드할 로컬 파일 절대 경로
        s3_key (str): S3 오브젝트 키 (build_s3_key()로 생성)

    Output:
        None

    Exception:
        RuntimeError: 업로드 실패 시 발생. 원본 BotoCoreError / ClientError를 래핑합니다.

    Description:
        - 업로드 오브젝트는 private(기본값)으로 설정됩니다.
        - ContentType은 application/pdf로 고정합니다.
    """
    settings = get_settings()
    client = _get_client()

    try:
        client.upload_file(
            Filename=local_path,
            Bucket=settings.S3_BUCKET_NAME,
            Key=s3_key,
            ExtraArgs={"ContentType": "application/pdf"},
        )
        logger.info("S3 업로드 완료: s3://%s/%s", settings.S3_BUCKET_NAME, s3_key)

    except (BotoCoreError, ClientError) as e:
        logger.error("S3 업로드 실패: %s → %s", local_path, e)
        raise RuntimeError(f"S3 업로드 실패: {e}") from e
