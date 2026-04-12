"""
clause-worker 직접 테스트 (백엔드 API 불필요).

Celery task를 직접 발행하고 RAG 검색 결과를 확인한다.

실행 전 필요한 것:
  1. clause-worker Celery 실행 중
  2. Redis 실행 중
  3. rag 스키마에 데이터 적재 완료

실행:
  uv run python -m pytest tests/test_worker_direct.py -v -s
  또는
  uv run python tests/test_worker_direct.py
"""

import sys
import time
from pathlib import Path

# clause-worker 루트를 path에 추가
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from worker.celery_app import celery_app

TIMEOUT_SEC = 120
TEST_CLAUSES = [
    "임차인은 계약갱신요구권을 포기한다.",
    "임차인은 임대인의 동의 없이 전입신고를 할 수 없다.",
    "임차인은 퇴거 시 도배 및 장판 교체 비용 전액을 부담한다.",
]


def send_and_wait(clause: str) -> list[dict]:
    """clause.search task 발행 후 결과 반환."""
    result = celery_app.send_task("clause.search", args=[clause], queue="clause")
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
    print(f"\n[입력] {clause}")

    chunks = send_and_wait(clause)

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
            print(f"\n[입력] {clause}")

            chunks = send_and_wait(clause)

            print(f"[결과] {len(chunks)}개 chunk 반환")
            for i, c in enumerate(chunks, 1):
                print(f"  [{i}] {c['title']} (score: {c['score']:.4f})")

            assert len(chunks) > 0
            assert all("content" in c and "title" in c and "score" in c for c in chunks)

        def test_multiple_clauses(self):
            """여러 특약 문장에 대해 모두 결과가 반환되는지 검증."""
            for clause in TEST_CLAUSES:
                print(f"\n[입력] {clause}")
                chunks = send_and_wait(clause)
                print(f"[결과] {len(chunks)}개 chunk")
                assert len(chunks) > 0, f"결과 없음: {clause}"

except ImportError:
    pass


if __name__ == "__main__":
    main()
