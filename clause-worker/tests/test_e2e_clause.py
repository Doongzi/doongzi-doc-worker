"""
독소조항 분석 E2E 테스트 (로컬 전용).

로컬에서 backend + clause-worker가 모두 실행 중일 때 전체 파이프라인을 검증한다.

실행 전 필요한 것:
  1. doongzi-backend 서버 실행 (localhost:8000)
  2. clause-worker Celery 실행
  3. rag 스키마에 데이터 적재 완료
  4. make seed (시드 유저/둥지 생성)

실행:
  uv run python -m pytest tests/test_e2e_clause.py -v -s
"""

import time
from pathlib import Path

import pytest
import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env.local")

BACKEND_URL = "http://localhost:8000"

# make seed로 생성되는 고정 시드 데이터
SEED_EMAIL = "seed-issuance@example.com"
SEED_PASSWORD = "Test1234!"

POLL_INTERVAL_SEC = 3
POLL_TIMEOUT_SEC = 120

TEST_CLAUSES = [
    "임차인은 계약갱신요구권을 포기한다.",
    "임차인은 임대인의 동의 없이 전입신고를 할 수 없다.",
    "임차인은 퇴거 시 도배 및 장판 교체 비용 전액을 부담한다.",
]


def _login() -> tuple[str, str]:
    """로그인 후 (access_token, nest_id) 반환."""
    resp = requests.post(
        f"{BACKEND_URL}/api/v1/auth/login",
        json={"email": SEED_EMAIL, "password": SEED_PASSWORD},
        timeout=10,
    )
    assert resp.status_code == 200, f"로그인 실패: {resp.text}"
    data = resp.json()["data"]
    access_token = data["access_token"]

    # 내 둥지 목록에서 첫 번째 둥지 사용
    nest_resp = requests.get(
        f"{BACKEND_URL}/api/v1/nests",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=10,
    )
    assert nest_resp.status_code == 200, f"둥지 조회 실패: {nest_resp.text}"
    nests = nest_resp.json()["data"]
    assert len(nests) > 0, "둥지가 없습니다. make seed를 먼저 실행하세요."
    nest_id = nests[0]["id"]

    return access_token, nest_id


def _analyze_url(nest_id: str) -> str:
    return f"{BACKEND_URL}/api/v1/nests/{nest_id}/analysis/clauses/analyze"


def _task_url(nest_id: str, task_id: str) -> str:
    return f"{BACKEND_URL}/api/v1/nests/{nest_id}/analysis/clauses/{task_id}"


def _poll_until_done(nest_id: str, task_id: str, headers: dict) -> dict:
    deadline = time.time() + POLL_TIMEOUT_SEC
    while time.time() < deadline:
        resp = requests.get(_task_url(nest_id, task_id), headers=headers, timeout=10)
        assert resp.status_code == 200, f"폴링 실패: {resp.status_code} {resp.text}"
        data = resp.json()["data"]
        status = data["status"]
        print(f"  [{task_id[:8]}...] status={status}")
        if status in ("SUCCESS", "FAILED"):
            return data
        time.sleep(POLL_INTERVAL_SEC)

    pytest.fail(f"task {task_id} 타임아웃 ({POLL_TIMEOUT_SEC}s 초과)")


# ──────────────────────────────────────────────
# 테스트
# ──────────────────────────────────────────────

class TestClauseE2E:

    @pytest.fixture(autouse=True)
    def setup(self):
        token, nest_id = _login()
        self.headers = {"Authorization": f"Bearer {token}"}
        self.nest_id = nest_id

    def test_single_clause_returns_success(self):
        """특약 1문장 분석이 SUCCESS로 완료되고 analysis 필드가 채워지는지 검증."""
        clause = TEST_CLAUSES[0]
        print(f"\n[입력] {clause}")

        resp = requests.post(
            _analyze_url(self.nest_id),
            headers=self.headers,
            json={"clauses": [clause]},
            timeout=10,
        )
        assert resp.status_code == 202, f"분석 요청 실패: {resp.text}"
        tasks = resp.json()["data"]
        assert len(tasks) == 1
        task_id = tasks[0]["task_id"]
        print(f"[task_id] {task_id}")

        result = _poll_until_done(self.nest_id, task_id, self.headers)

        assert result["status"] == "SUCCESS", f"FAILED: error_code={result.get('error_code')}"
        analysis = result["analysis"]
        assert analysis is not None
        assert analysis["status"] in ("TOXIC_MANDATORY", "TOXIC_CONDITIONAL", "CAUTION", "NORMAL")
        assert analysis["explanation"]
        assert analysis["model_used"]

        print(f"[결과] status={analysis['status']}")
        print(f"[결과] category={analysis['category']}")
        print(f"[결과] legal_basis={analysis['legal_basis']}")
        print(f"[결과] explanation={analysis['explanation']}")
        print(f"[결과] tenant_advice={analysis['tenant_advice']}")

    def test_multiple_clauses_all_complete(self):
        """여러 특약을 한 번에 보내면 각각 task_id가 생성되고 모두 완료되는지 검증."""
        print(f"\n[입력] {len(TEST_CLAUSES)}개 특약")

        resp = requests.post(
            _analyze_url(self.nest_id),
            headers=self.headers,
            json={"clauses": TEST_CLAUSES},
            timeout=10,
        )
        assert resp.status_code == 202
        tasks = resp.json()["data"]
        assert len(tasks) == len(TEST_CLAUSES), "task 수가 입력 문장 수와 다름"

        results = {}
        for t in tasks:
            result = _poll_until_done(self.nest_id, t["task_id"], self.headers)
            results[t["task_id"]] = result

        for task_id, result in results.items():
            assert result["status"] == "SUCCESS", (
                f"task {task_id} FAILED: {result.get('error_code')}"
            )
            print(f"  [{task_id[:8]}...] {result['input_clause'][:30]} → {result['analysis']['status']}")

    def test_response_schema(self):
        """응답 스키마 필드 존재 여부 검증."""
        resp = requests.post(
            _analyze_url(self.nest_id),
            headers=self.headers,
            json={"clauses": [TEST_CLAUSES[0]]},
            timeout=10,
        )
        assert resp.status_code == 202
        task_id = resp.json()["data"][0]["task_id"]
        result = _poll_until_done(self.nest_id, task_id, self.headers)

        if result["status"] == "SUCCESS":
            analysis = result["analysis"]
            required_keys = {"status", "explanation", "rag_sources", "model_used", "created_at"}
            assert required_keys.issubset(analysis.keys()), (
                f"누락된 필드: {required_keys - analysis.keys()}"
            )
            assert isinstance(analysis["rag_sources"], list)
