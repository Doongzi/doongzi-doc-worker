# clause-worker

독소조항 RAG 분석 전용 Celery worker.

- GPU 추론: `intfloat/multilingual-e5-large` (임베딩), `BAAI/bge-reranker-v2-m3` (reranking)
- DB: PostgreSQL `rag` 스키마 (source_document, chunk, chunk_embedding)
- Queue: Redis `clause` 구독

---

## 로컬 최초 세팅

### 1. 환경변수 설정

```bash
cp .env.example .env.local
# .env.local의 DB 정보를 doongzi-backend/.env.local과 맞게 수정
```

### 2. rag 스키마 생성

backend DB 컨테이너가 올라온 상태에서 실행 (POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB는 `doongzi-backend/.env.local` 참고):

```bash
PGPASSWORD=<POSTGRES_PASSWORD> psql -h localhost -U <POSTGRES_USER> -d <POSTGRES_DB> -f db/schema.sql
```

### 3. 데이터 적재 (법령/판례 .doc 파일)

`data/` 폴더에 `.doc` 파일을 넣고 실행:

```bash
uv run python -m ingestion.run_ingestion
```

> 파일 목록은 팀 노션 "Documents/법률 DATA" 참고. 법령 개정 시 해당 파일만 교체 후 재실행.

### 4. worker 실행

```bash
# Docker (GPU 필요)
docker compose up -d

# 또는 로컬 직접 실행
uv run celery -A worker.celery_app worker -Q clause --concurrency=1 --loglevel=info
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
└── .env.example
```
