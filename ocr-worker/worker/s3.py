import boto3
from worker.config import settings


def get_s3_client():
    kwargs = {"region_name": settings.AWS_REGION}
    if settings.S3_ENDPOINT_URL:
        kwargs["endpoint_url"] = settings.S3_ENDPOINT_URL
    return boto3.client("s3", **kwargs)


def download_pdf(s3_key: str, dest_path: str) -> None:
    """S3에서 PDF를 dest_path로 다운로드한다."""
    client = get_s3_client()
    client.download_file(settings.S3_BUCKET, s3_key, dest_path)
    print(f"[S3] downloaded s3://{settings.S3_BUCKET}/{s3_key} → {dest_path}", flush=True)
