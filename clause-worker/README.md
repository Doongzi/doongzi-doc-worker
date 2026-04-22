# clause-worker

독소조항 RAG 분석 전용 Celery worker.

- GPU 추론: `intfloat/multilingual-e5-large` (임베딩), `BAAI/bge-reranker-v2-m3` (reranking)
- DB: PostgreSQL `rag` 스키마 (source_document, chunk, chunk_embedding)
- Queue: Redis `clause` 구독

---

## 로컬 실행 (doongzi-backend와 같은 머신)

### 1. 백엔드 서버 실행

```bash
cd doongzi-backend
make up       # DB, Redis, API, Celery worker/beat 컨테이너 시작
make migrate  # DB 스키마 마이그레이션
make seed     # 테스트용 시드 유저/둥지 생성
```

> DB를 초기화해야 할 때는 `make clean` 후 위 순서 반복

### 2. 데이터 적재 (법령/판례 .doc 파일, 최초 1회)

`data/` 폴더에 `.doc` 파일을 넣고 실행:

```bash
uv run python -m ingestion.run_ingestion
```

> 파일 목록은 팀 노션 "Documents/법률 DATA" 참고. 법령 개정 시 해당 파일만 교체 후 재실행.

### 3. clause-worker 실행

```bash
cd clause-worker
docker compose up -d
```

`db-init` 컨테이너가 먼저 `rag` 스키마를 생성한 뒤 worker가 시작됩니다.

```bash
docker compose logs -f clause-worker
# "celery@... ready." 나오면 준비 완료
```

### 4. 특약 분석 테스트

**로그인**
```bash
curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email": "seed-issuance@example.com", "password": "Test1234!"}'
# 응답에서 access_token 복사
```

**둥지 ID 조회**
```bash
curl -s http://localhost:8000/api/v1/nests \
  -H "Authorization: Bearer <access_token>"
# 응답에서 data[0].id 복사
```

**특약 분석 요청**
```bash
curl -s -X POST http://localhost:8000/api/v1/nests/<nest_id>/analysis/clauses/analyze \
  -H "Authorization: Bearer <access_token>" \
  -H "Content-Type: application/json" \
  -d '{"clauses": ["임차인은 계약갱신요구권을 포기한다."]}'
# 응답에서 data[0].task_id 복사
```

**결과 조회 (status가 SUCCESS/FAILED 될 때까지 반복)**
```bash
curl -s http://localhost:8000/api/v1/nests/<nest_id>/analysis/clauses/<task_id> \
  -H "Authorization: Bearer <access_token>"
```

---

## EC2 연동 실행 (백엔드가 EC2에 있는 경우)

Tailscale로 EC2의 Redis에 연결하고, RDS는 SSH 터널을 통해 접근합니다. GPU가 있는 로컬 머신에서 worker를 실행합니다.

### 사전 조건

- Tailscale 연결 상태 확인: `ping 100.94.251.117`
- `.env.dev` 설정 확인

### 1. 데이터 적재 (최초 1회 또는 법령 갱신 시)

RDS는 퍼블릭 접근이 막혀 있으므로 SSH 터널을 먼저 열어야 합니다.

```bash
# 터널 열기 (인제스천용 — 127.0.0.1 바인딩)
ssh -N -L 5432:doongzi-dev-database.cf0omq80qbdk.ap-northeast-2.rds.amazonaws.com:5432 \
  -i ~/.ssh/doongzi-key.pem ubuntu@3.38.144.77 &

# RAG 스키마 적용 (최초 1회)
psql "postgresql://doongzi:doongzi@localhost:5432/doongzi?sslmode=require" \
  -f db/schema.sql

# 인제스천 실행
DATABASE_URL="postgresql://doongzi:doongzi@localhost:5432/doongzi?sslmode=require" \
  ENV_MODE=dev \
  uv run python -m ingestion.run_ingestion

# 터널 종료
pkill -f "5432:doongzi-dev-database"
```

> **참고:** `vector` 익스텐션은 RDS superuser만 생성 가능합니다. 최초 1회 마스터 유저로 실행 필요:
> `psql "postgresql://<마스터유저>:<비밀번호>@localhost:5432/doongzi?sslmode=require" -c "CREATE EXTENSION IF NOT EXISTS vector;"`

### 2. worker 실행

worker가 RDS에 접근할 때는 Docker 컨테이너 내부에서 호스트를 통해 터널을 사용합니다. 터널을 `0.0.0.0`으로 바인딩해야 컨테이너에서 접근 가능합니다.

```bash
# 터널 열기 (워커용 — 0.0.0.0 바인딩)
ssh -N -L 0.0.0.0:5432:doongzi-dev-database.cf0omq80qbdk.ap-northeast-2.rds.amazonaws.com:5432 \
  -i ~/.ssh/doongzi-key.pem ubuntu@3.38.144.77 &

# db-init은 컨테이너 내부에서 RDS 직접 접근 불가 → --no-deps로 워커만 기동
ENV_FILE=.env.dev docker compose up -d clause-worker --no-deps
```

### 3. 로그 확인

```bash
docker compose logs -f clause-worker
```

`celery@... ready.` 메시지가 나오면 준비 완료입니다.

### 4. RDS 결과 확인

터널이 열려있는 상태에서 psql로 직접 조회합니다:

```bash
psql "postgresql://doongzi:doongzi@localhost:5432/doongzi?sslmode=require"
```

```sql
-- clause_task 처리 결과 확인
SELECT id, status, error_code, worker_id, updated_at
FROM public.clause_task
ORDER BY updated_at DESC
LIMIT 10;

-- rag 데이터 적재 현황 확인
SELECT sd.title, sd.doc_type, count(*) AS chunk_count
FROM rag.chunk c
JOIN rag.source_document sd ON sd.id = c.source_document_id
GROUP BY sd.title, sd.doc_type;
```

---

## 파일 구조

```
clause-worker/
├── data/              # .doc 원본 파일 (gitignore)
├── db/
│   └── schema.sql     # rag 스키마 DDL
├── ingestion/
│   ├── parser.py      # .doc → ParsedDocument
│   ├── loader.py      # source_document + chunk INSERT
│   ├── embedder.py    # chunk → chunk_embedding
│   └── run_ingestion.py
├── worker/
│   ├── celery_app.py
│   ├── config.py
│   ├── db.py
│   ├── embedder.py    # embed_query, rerank (GPU)
│   └── tasks.py       # clause.search task
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── .env.local         # 로컬 실행용
└── .env.dev           # EC2 연동 실행용
```
