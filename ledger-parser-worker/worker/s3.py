import logging

import boto3

from worker.config import settings

logger = logging.getLogger("ledger_parser.s3")


def get_s3_client():
    """S3 클라이언트를 생성하여 반환합니다."""
    kwargs = {"region_name": settings.AWS_REGION}
    if settings.S3_ENDPOINT_URL:
        kwargs["endpoint_url"] = settings.S3_ENDPOINT_URL
    return boto3.client("s3", **kwargs)


def download_pdf(s3_key: str, dest_path: str) -> None:
    """S3에서 PDF를 dest_path로 다운로드합니다."""
    client = get_s3_client()
    client.download_file(settings.S3_BUCKET_NAME, s3_key, dest_path)
    logger.info(
        "S3 downloaded: s3://%s/%s -> %s",
        settings.S3_BUCKET_NAME,
        s3_key,
        dest_path,
    )
