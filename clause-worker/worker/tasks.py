"""
clause.search Celery task.

Input:  clause_task_ids (list[str]) — public.clause_task PK 목록 (UUID 문자열, clause_texts와 1:1)
        clause_texts    (list[str]) — 분석할 특약 문장 목록
Output: list[list[dict]]            — 특약별 top-N reranked chunks (ChunkResult 직렬화, 입력 순서와 1:1)
"""
import logging

from worker.celery_app import celery_app
from worker.config import get_settings
from worker.db import get_connection, release_connection
from worker.embedder import embed_queries, rerank_batch

logger = logging.getLogger("clause.tasks")

FTS_WEIGHT = 0.4
VEC_WEIGHT = 0.6
RRF_K = 60


def _update_clause_task(clause_task_id: str, status: str, error_code: str | None = None, worker_id: str | None = None) -> None:
    """public.clause_task 상태 업데이트 (search_path에 public 포함)."""
    fields = ["status = %(status)s", "updated_at = NOW()"]
    params: dict = {"status": status, "task_id": clause_task_id}

    if error_code is not None:
        fields.append("error_code = %(error_code)s")
        params["error_code"] = error_code

    if worker_id is not None:
        fields.append("worker_id = %(worker_id)s")
        params["worker_id"] = worker_id

    sql = f"UPDATE clause_task SET {', '.join(fields)} WHERE id = %(task_id)s::uuid AND status NOT IN ('SUCCESS', 'FAILED')"

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
        conn.commit()
    finally:
        release_connection(conn)


@celery_app.task(name="clause.search", bind=True, max_retries=2)
def search(self, clause_task_ids: list[str], clause_texts: list[str]) -> list[list[dict]]:
    """
    특약 목록 전체를 배치로 처리해 GPU 호출을 최소화.

    1. 전체 task PROCESSING 전환 + worker_id 기록
    2. embed_queries: 전체 텍스트 배치 임베딩 (GPU 1회)
    3. 각 특약마다 hybrid_search_rrf (DB 순차)
    4. rerank_batch: 전체 (query, passages) 배치 rerank (GPU 1회)
    5. list[list[dict]] 반환 (입력 순서와 1:1 대응)
    """
    settings = get_settings()

    for clause_task_id in clause_task_ids:
        _update_clause_task(
            clause_task_id,
            status="PROCESSING",
            worker_id=settings.WORKER_ID,
        )

    try:
        query_vectors = embed_queries(clause_texts)
    except Exception as exc:
        logger.exception("embed_queries 실패")
        if self.request.retries >= self.max_retries:
            for clause_task_id in clause_task_ids:
                _update_clause_task(clause_task_id, status="FAILED", error_code="ANALYSIS_FAILED")
        raise self.retry(exc=exc, countdown=5)

    all_rows: list[list[dict]] = []
    try:
        for clause_text, query_vector in zip(clause_texts, query_vectors):
            rows = _hybrid_search_rrf(query_vector, clause_text, settings.RETRIEVAL_TOP_K)
            all_rows.append(rows)
    except Exception as exc:
        logger.exception("hybrid_search 실패")
        if self.request.retries >= self.max_retries:
            for clause_task_id in clause_task_ids:
                _update_clause_task(clause_task_id, status="FAILED", error_code="ANALYSIS_FAILED")
        raise self.retry(exc=exc, countdown=5)

    queries_passages = [
        (clause_text, [r["content"] for r in rows])
        for clause_text, rows in zip(clause_texts, all_rows)
    ]

    try:
        all_scores = rerank_batch(queries_passages)
    except Exception as exc:
        logger.exception("rerank_batch 실패")
        if self.request.retries >= self.max_retries:
            for clause_task_id in clause_task_ids:
                _update_clause_task(clause_task_id, status="FAILED", error_code="ANALYSIS_FAILED")
        raise self.retry(exc=exc, countdown=5)

    results = []
    for rows, scores in zip(all_rows, all_scores):
        if not rows:
            results.append([])
            continue

        ranked = sorted(
            zip(rows, scores),
            key=lambda x: x[1],
            reverse=True,
        )[: settings.RERANK_TOP_N]

        results.append([
            {
                "chunk_id": r["chunk_id"],
                "source_document_id": r["source_document_id"],
                "title": r["title"],
                "doc_type": r["doc_type"],
                "chunk_index": r["chunk_index"],
                "content": r["content"],
                "score": float(score),
            }
            for r, score in ranked
        ])

    return results


def _hybrid_search_rrf(query_vector: list[float], query_text: str, top_k: int) -> list[dict]:
    """
    단일 커넥션에서 FTS + Vector를 WITH 절로 동시에 실행한 뒤 RRF로 결합.
    search_path=rag 이므로 테이블명에 prefix 없음.
    """
    sql = """
        WITH fts AS (
            SELECT
                c.id              AS chunk_id,
                c.source_document_id,
                sd.title,
                sd.doc_type,
                c.chunk_index,
                c.content,
                ROW_NUMBER() OVER (
                    ORDER BY ts_rank(to_tsvector('simple', c.content), plainto_tsquery('simple', %(query)s)) DESC
                ) AS rank
            FROM chunk c
            JOIN source_document sd ON sd.id = c.source_document_id
            WHERE to_tsvector('simple', c.content) @@ plainto_tsquery('simple', %(query)s)
            ORDER BY ts_rank(to_tsvector('simple', c.content), plainto_tsquery('simple', %(query)s)) DESC
            LIMIT %(candidate_k)s
        ),
        vec AS (
            SELECT
                c.id              AS chunk_id,
                c.source_document_id,
                sd.title,
                sd.doc_type,
                c.chunk_index,
                c.content,
                ROW_NUMBER() OVER (
                    ORDER BY ce.embedding <=> %(vector)s::vector
                ) AS rank
            FROM chunk_embedding ce
            JOIN chunk c ON c.id = ce.chunk_id
            JOIN source_document sd ON sd.id = c.source_document_id
            ORDER BY ce.embedding <=> %(vector)s::vector
            LIMIT %(candidate_k)s
        )
        SELECT 'fts' AS src, chunk_id, source_document_id, title, doc_type, chunk_index, content, rank FROM fts
        UNION ALL
        SELECT 'vec' AS src, chunk_id, source_document_id, title, doc_type, chunk_index, content, rank FROM vec
    """
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, {"query": query_text, "vector": query_vector, "candidate_k": top_k * 2})
            rows = [dict(r) for r in cur.fetchall()]
    finally:
        release_connection(conn)

    fts_results = [r for r in rows if r["src"] == "fts"]
    vec_results = [r for r in rows if r["src"] == "vec"]

    all_chunks: dict[int, dict] = {}
    for r in fts_results + vec_results:
        cid = r["chunk_id"]
        if cid not in all_chunks:
            all_chunks[cid] = r

    rrf_scores: dict[int, float] = {}

    for r in fts_results:
        cid = r["chunk_id"]
        rrf_scores[cid] = rrf_scores.get(cid, 0) + FTS_WEIGHT / (RRF_K + r["rank"])

    for r in vec_results:
        cid = r["chunk_id"]
        rrf_scores[cid] = rrf_scores.get(cid, 0) + VEC_WEIGHT / (RRF_K + r["rank"])

    sorted_ids = sorted(rrf_scores, key=lambda x: rrf_scores[x], reverse=True)

    return [all_chunks[cid] for cid in sorted_ids[:top_k]]
