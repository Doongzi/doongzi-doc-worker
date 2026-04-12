"""
독소조항 분석 E2E 테스트.

실행 전 필요한 것:
  1. doongzi-backend 서버 실행 (localhost:8000)
  2. clause-worker Celery 실행
  3. .env.local에 아래 변수 설정 (또는 환경변수로 직접 전달)

환경변수:
  BACKEND_URL      기본값: http://localhost:8000
  NEST_ID          테스트에 사용할 둥지 ID (필수)
  NEST_OWNER_ID    해당 둥지의 소유자 user_id (필수)
  JWT_SECRET_KEY   doongzi-backend/.env.local의 JWT_SECRET_KEY (필수)

실행:
  uv run python -m pytest tests/test_e2e_clause.py -v -s
  또는
  NEST_ID=... NEST_OWNER_ID=... JWT_SECRET_KEY=... uv run python -m pytest tests/test_e2e_clause.py -v -s
"""

import os
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import jwt
import pytest
import requests
from dotenv import load_dotenv

# .env.local 로드 (없어도 환경변수로 대체 가능)
load_dotenv(Path(__file__).resolve().parents[1] / ".env.local")

BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8000")
NEST_ID = os.getenv("NEST_ID", "")
NEST_OWNER_ID = os.getenv("NEST_OWNER_ID", "")
JWT_SECRET = os.getenv("JWT_SECRET_KEY", "")

# 폴링 설정
POLL_INTERVAL_SEC = 3
POLL_TIMEOUT_SEC = 120

# 테스트할 특약 문장 목록
TEST_CLAUSES = [
    "임차인은 계약갱신요구권을 포기한다.",
    "임차인은 임대인의 동의 없이 전입신고를 할 수 없다.",
    "임차인은 퇴거 시 도배 및 장판 교체 비용 전액을 부담한다.",
]


def _make_token() -> str:
    payload = {
        "sub": NEST_OWNER_ID,
        "exp": datetime.now(tz=timezone.utc) + timedelta(hours=1),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def _analyze_url() -> str:
    return f"{BACKEND_URL}/api/v1/nests/{NEST_ID}/analysis/clauses/analyze"


def _task_url(task_id: str) -> str:
    return f"{BACKEND_URL}/api/v1/nests/{NEST_ID}/analysis/clauses/{task_id}"


def _poll_until_done(task_id: str, headers: dict) -> dict:
    """SUCCESS 또는 FAILED가 될 때까지 폴링. 타임아웃 시 pytest.fail."""
    deadline = time.time() + POLL_TIMEOUT_SEC
    while time.time() < deadline:
        resp = requests.get(_task_url(task_id), headers=headers, timeout=10)
        assert resp.status_code == 200, f"폴링 실패: {resp.status_code} {resp.text}"
        data = resp.json()["data"]
        status = data["status"]
        print(f"  [{task_id[:8]}...] status={status}")
        if status in ("SUCCESS", "FAILED"):
            return data
        time.sleep(POLL_INTERVAL_SEC)

    pytest.fail(f"task {task_id} 타임아웃 ({POLL_TIMEOUT_SEC}s 초과)")


# ──────────────────────────────────────────────
# 사전 조건 검사
# ──────────────────────────────────────────────

def _missing_env() -> list[str]:
    missing = []
    if not NEST_ID:
        missing.append("NEST_ID")
    if not NEST_OWNER_ID:
        missing.append("NEST_OWNER_ID")
    if not JWT_SECRET:
        missing.append("JWT_SECRET_KEY")
    return missing


def _backend_reachable() -> bool:
    try:
        requests.get(f"{BACKEND_URL}/health", timeout=3)
        return True
    except requests.ConnectionError:
        return False


requires_env = pytest.mark.skipif(
    bool(_missing_env()),
    reason=f"환경변수 누락: {_missing_env()}",
)
requires_backend = pytest.mark.skipif(
    not _backend_reachable(),
    reason=f"백엔드 서버({BACKEND_URL})에 연결할 수 없음",
)


# ──────────────────────────────────────────────
# 테스트
# ──────────────────────────────────────────────

class TestClauseE2E:

    @pytest.fixture(autouse=True)
    def headers(self):
        self.headers = {"Authorization": f"Bearer {_make_token()}"}

    @requires_env
    @requires_backend
    def test_single_clause_returns_success(self):
        """특약 1문장 분석이 SUCCESS로 완료되고 analysis 필드가 채워지는지 검증."""
        clause = TEST_CLAUSES[0]
        print(f"\n[입력] {clause}")

        # 1. 분석 요청
        resp = requests.post(
            _analyze_url(),
            headers=self.headers,
            json={"clauses": [clause]},
            timeout=10,
        )
        assert resp.status_code == 202, f"분석 요청 실패: {resp.text}"
        tasks = resp.json()["data"]
        assert len(tasks) == 1
        task_id = tasks[0]["task_id"]
        print(f"[task_id] {task_id}")

        # 2. 결과 폴링
        result = _poll_until_done(task_id, self.headers)

        # 3. 검증
        assert result["status"] == "SUCCESS", f"FAILED: error_code={result.get('error_code')}"
        analysis = result["analysis"]
        assert analysis is not None
        assert analysis["status"] in (
            "TOXIC_MANDATORY",
            "TOXIC_CONDITIONAL",
            "CAUTION",
            "NORMAL",
        )
        assert analysis["explanation"]
        assert analysis["model_used"]

        print(f"[결과] status={analysis['status']}")
        print(f"[결과] category={analysis['category']}")
        print(f"[결과] legal_basis={analysis['legal_basis']}")
        print(f"[결과] explanation={analysis['explanation']}")
        print(f"[결과] tenant_advice={analysis['tenant_advice']}")

    @requires_env
    @requires_backend
    def test_multiple_clauses_all_complete(self):
        """여러 특약을 한 번에 보내면 각각 task_id가 생성되고 모두 완료되는지 검증."""
        print(f"\n[입력] {len(TEST_CLAUSES)}개 특약")

        # 1. 분석 요청
        resp = requests.post(
            _analyze_url(),
            headers=self.headers,
            json={"clauses": TEST_CLAUSES},
            timeout=10,
        )
        assert resp.status_code == 202
        tasks = resp.json()["data"]
        assert len(tasks) == len(TEST_CLAUSES), "task 수가 입력 문장 수와 다름"

        task_ids = [t["task_id"] for t in tasks]
        print(f"[task_ids] {task_ids}")

        # 2. 각 task 폴링
        results = {}
        for task_id in task_ids:
            result = _poll_until_done(task_id, self.headers)
            results[task_id] = result

        # 3. 검증
        for task_id, result in results.items():
            assert result["status"] == "SUCCESS", (
                f"task {task_id} FAILED: {result.get('error_code')}"
            )
            print(f"  [{task_id[:8]}...] {result['input_clause'][:30]} → {result['analysis']['status']}")

    @requires_env
    @requires_backend
    def test_response_schema(self):
        """응답 스키마 필드 존재 여부 검증."""
        resp = requests.post(
            _analyze_url(),
            headers=self.headers,
            json={"clauses": [TEST_CLAUSES[0]]},
            timeout=10,
        )
        assert resp.status_code == 202
        task_id = resp.json()["data"][0]["task_id"]
        result = _poll_until_done(task_id, self.headers)

        if result["status"] == "SUCCESS":
            analysis = result["analysis"]
            required_keys = {"status", "explanation", "rag_sources", "model_used", "created_at"}
            assert required_keys.issubset(analysis.keys()), (
                f"누락된 필드: {required_keys - analysis.keys()}"
            )
            assert isinstance(analysis["rag_sources"], list)
