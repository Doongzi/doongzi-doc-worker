"""
clause-worker 직접 테스트 (백엔드 API 불필요).

Celery task를 직접 발행하고 RAG 검색 결과를 확인한다.

실행 전 필요한 것:
  1. clause-worker Celery 실행 중
  2. Redis 실행 중
  3. rag 스키마에 데이터 적재 완료

실행:
  ENV_MODE=dev uv run python -m pytest tests/test_worker_direct.py -v -s
  또는
  ENV_MODE=dev uv run python tests/test_worker_direct.py
"""

import os
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[1]

# clause-worker 루트를 path에 추가
sys.path.insert(0, str(ROOT_DIR))

ENV_MODE = os.environ.get("ENV_MODE", "dev")
load_dotenv(ROOT_DIR / f".env.{ENV_MODE}")


os.environ.setdefault("REDIS_TLS", "false")

from worker.celery_app import celery_app

TIMEOUT_SEC = 120
TEST_CLAUSES = [
    "임차인은 계약갱신요구권을 포기한다.",
    "임차인은 임대인의 동의 없이 전입신고를 할 수 없다.",
    "임차인은 퇴거 시 도배 및 장판 교체 비용 전액을 부담한다.",
]


DUMMY_TASK_IDS = [f"00000000-0000-0000-0000-{i:012d}" for i in range(len(TEST_CLAUSES))]


def _redact_url(url: str) -> str:
    parsed = urlsplit(url)
    if "@" not in parsed.netloc:
        return url

    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    return parsed._replace(netloc=f"***@{host}{port}").geturl()


def _require_redis() -> None:
    """Redis 연결 문제를 Celery retry traceback 대신 빠르게 설명한다."""
    from redis import Redis
    from redis.exceptions import RedisError

    urls = [
        ("broker", celery_app.conf.broker_url),
        ("result backend", celery_app.conf.result_backend),
    ]
    for label, url in urls:
        try:
            Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2).ping()
        except RedisError:
            safe_url = _redact_url(str(url))
            raise RuntimeError(
                f"Redis {label}에 연결할 수 없습니다: {safe_url}. "
                f"현재 ENV_MODE={ENV_MODE}입니다. .env.{ENV_MODE}의 Redis 설정과 "
                "Tailscale/VPN 연결, 보안그룹, REDIS_TLS 값을 확인하세요."
            ) from None


def send_and_wait(clause_task_ids: list[str], clause_texts: list[str]) -> list[list[dict]]:
    """clause.search task 발행 후 결과 반환."""
    _require_redis()

    result = celery_app.send_task(
        "clause.search",
        args=[clause_task_ids, clause_texts],
        queue="clause",
    )
    print(f"  task_id: {result.id}")

    deadline = time.time() + TIMEOUT_SEC
    while time.time() < deadline:
        if result.ready():
            break
        print(f"  대기 중...")
        time.sleep(3)
    else:
        raise TimeoutError(f"task {result.id} 타임아웃 ({TIMEOUT_SEC}s)")

    if result.failed():
        raise RuntimeError(f"task 실패: {result.result}")

    return result.result


def main():
    clause = TEST_CLAUSES[0]
    task_id = DUMMY_TASK_IDS[0]
    print(f"\n[입력] {clause}")

    all_chunks = send_and_wait([task_id], [clause])
    chunks = all_chunks[0]

    print(f"\n[결과] {len(chunks)}개 chunk 반환")
    for i, c in enumerate(chunks, 1):
        print(f"  [{i}] {c['title']} (score: {c['score']:.4f})")
        print(f"       {c['content'][:80]}...")

    assert len(chunks) > 0, "검색 결과가 비어있음"
    assert all("content" in c and "title" in c for c in chunks), "chunk 필드 누락"
    print("\n✅ PASSED")


# ──────────────────────────────────────────────
# pytest 테스트
# ──────────────────────────────────────────────

try:
    import pytest

    class TestWorkerDirect:

        def test_search_returns_relevant_chunks(self):
            """clause.search task가 관련 chunk를 반환하는지 검증."""
            clause = TEST_CLAUSES[0]
            task_id = DUMMY_TASK_IDS[0]
            print(f"\n[입력] {clause}")

            all_chunks = send_and_wait([task_id], [clause])
            chunks = all_chunks[0]

            print(f"[결과] {len(chunks)}개 chunk 반환")
            for i, c in enumerate(chunks, 1):
                print(f"  [{i}] {c['title']} (score: {c['score']:.4f})")

            assert len(chunks) > 0
            assert all("content" in c and "title" in c and "score" in c for c in chunks)

        def test_multiple_clauses(self):
            """여러 특약 문장에 대해 배치 결과가 입력 순서와 1:1 대응되는지 검증."""
            print(f"\n[입력] {len(TEST_CLAUSES)}개 특약")

            all_chunks = send_and_wait(DUMMY_TASK_IDS, TEST_CLAUSES)

            assert len(all_chunks) == len(TEST_CLAUSES), "결과 수가 입력 수와 다름"
            for clause, chunks in zip(TEST_CLAUSES, all_chunks):
                print(f"  {clause[:30]} → {len(chunks)}개 chunk")
                assert len(chunks) > 0, f"결과 없음: {clause}"

except ImportError:
    pass


if __name__ == "__main__":
    main()
