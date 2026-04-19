"""
clause.search Celery task.

Input:  clause_task_id (str) — public.clause_task PK (UUID 문자열)
        clause_text    (str) — 사용자가 입력한 특약 문장
Output: list[dict]           — top-N reranked chunks (ChunkResult 직렬화)
"""
import logging

from worker.celery_app import celery_app
from worker.config import get_settings
from worker.db import get_connection
from worker.embedder import embed_query, rerank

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

    sql = f"UPDATE clause_task SET {', '.join(fields)} WHERE id = %(task_id)s::uuid"

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


@celery_app.task(name="clause.search", bind=True, max_retries=2)
def search(self, clause_task_id: str, clause_text: str) -> list[dict]:
    """
    1. PROCESSING + worker_id를 public.clause_task에 기록
    2. embed_query로 쿼리 벡터 생성 (GPU)
    3. FTS + pgvector 각각 검색 후 RRF로 결합
    4. reranker로 top-N 선별 (GPU)
    5. ChunkResult list 반환 → chain의 process_llm task로 전달
    """
    settings = get_settings()

    _update_clause_task(
        clause_task_id,
        status="PROCESSING",
        worker_id=settings.WORKER_ID,
    )

    try:
        query_vector = embed_query(clause_text)
    except Exception as exc:
        logger.exception("embed_query 실패: clause_task_id=%s", clause_task_id)
        if self.request.retries >= self.max_retries:
            _update_clause_task(clause_task_id, status="FAILED", error_code="ANALYSIS_FAILED")
        raise self.retry(exc=exc, countdown=5)

    try:
        rows = _hybrid_search_rrf(query_vector, clause_text, settings.RETRIEVAL_TOP_K)
    except Exception as exc:
        logger.exception("hybrid_search 실패: clause_task_id=%s", clause_task_id)
        if self.request.retries >= self.max_retries:
            _update_clause_task(clause_task_id, status="FAILED", error_code="ANALYSIS_FAILED")
        raise self.retry(exc=exc, countdown=5)

    if not rows:
        return []

    passages = [r["content"] for r in rows]
    scores = rerank(clause_text, passages)

    ranked = sorted(
        zip(rows, scores),
        key=lambda x: x[1],
        reverse=True,
    )[: settings.RERANK_TOP_N]

    return [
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
    ]


def _fts_search(query_text: str, top_k: int) -> list[dict]:
    """FTS 검색 후 rank 포함해서 반환"""
    sql = """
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
        LIMIT %(top_k)s
    """
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, {"query": query_text, "top_k": top_k})
            return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def _vector_search(query_vector: list[float], top_k: int) -> list[dict]:
    """pgvector cosine 검색 후 rank 포함해서 반환"""
    sql = """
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
        LIMIT %(top_k)s
    """
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, {"vector": query_vector, "top_k": top_k})
            return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def _hybrid_search_rrf(query_vector: list[float], query_text: str, top_k: int) -> list[dict]:
    """
    FTS + Vector 결과를 RRF로 결합.
    search_path=rag 이므로 테이블명에 prefix 없음.
    """
    fts_results = _fts_search(query_text, top_k=top_k * 2)
    vec_results = _vector_search(query_vector, top_k=top_k * 2)

    # chunk_id → chunk dict
    all_chunks: dict[int, dict] = {}
    for r in fts_results + vec_results:
        cid = r["chunk_id"]
        if cid not in all_chunks:
            all_chunks[cid] = r

    # RRF 점수 계산
    rrf_scores: dict[int, float] = {}

    for r in fts_results:
        cid = r["chunk_id"]
        rrf_scores[cid] = rrf_scores.get(cid, 0) + FTS_WEIGHT / (RRF_K + r["rank"])

    for r in vec_results:
        cid = r["chunk_id"]
        rrf_scores[cid] = rrf_scores.get(cid, 0) + VEC_WEIGHT / (RRF_K + r["rank"])

    # 정렬 후 top_k 반환
    sorted_ids = sorted(rrf_scores, key=lambda x: rrf_scores[x], reverse=True)

    return [all_chunks[cid] for cid in sorted_ids[:top_k]]
