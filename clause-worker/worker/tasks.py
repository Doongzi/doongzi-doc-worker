"""
clause.search Celery task.

Input:  clause_text (str) — 사용자가 입력한 특약 문장
Output: list[dict]        — top-N reranked chunks (ChunkResult 직렬화)
"""
import logging

from worker.celery_app import celery_app
from worker.config import get_settings
from worker.db import get_connection
from worker.embedder import embed_query, rerank

logger = logging.getLogger("clause.tasks")


@celery_app.task(name="clause.search", bind=True, max_retries=2)
def search(self, clause_text: str) -> list[dict]:
    """
    1. embed_query로 쿼리 벡터 생성 (GPU)
    2. pgvector cosine 검색 + FTS 검색 (hybrid)
    3. reranker로 top-N 선별 (GPU)
    4. ChunkResult list 반환
    """
    settings = get_settings()

    try:
        query_vector = embed_query(clause_text)
    except Exception as exc:
        logger.exception("embed_query 실패")
        raise self.retry(exc=exc, countdown=5)

    try:
        rows = _hybrid_search(query_vector, clause_text, settings.RETRIEVAL_TOP_K)
    except Exception as exc:
        logger.exception("hybrid_search 실패")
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


def _hybrid_search(query_vector: list[float], query_text: str, top_k: int) -> list[dict]:
    """
    pgvector cosine 검색과 FTS 검색을 UNION 후 중복 제거.
    search_path=rag 이므로 테이블명에 prefix 없음.
    """
    sql = """
        WITH vector_hits AS (
            SELECT
                c.id              AS chunk_id,
                c.source_document_id,
                sd.title,
                sd.doc_type,
                c.chunk_index,
                c.content,
                1 - (ce.embedding <=> %(vector)s::vector) AS cosine_sim
            FROM chunk_embedding ce
            JOIN chunk c ON c.id = ce.chunk_id
            JOIN source_document sd ON sd.id = c.source_document_id
            ORDER BY ce.embedding <=> %(vector)s::vector
            LIMIT %(top_k)s
        ),
        fts_hits AS (
            SELECT
                c.id              AS chunk_id,
                c.source_document_id,
                sd.title,
                sd.doc_type,
                c.chunk_index,
                c.content,
                ts_rank(to_tsvector('simple', c.content), plainto_tsquery('simple', %(query)s)) AS cosine_sim
            FROM chunk c
            JOIN source_document sd ON sd.id = c.source_document_id
            WHERE to_tsvector('simple', c.content) @@ plainto_tsquery('simple', %(query)s)
            LIMIT %(top_k)s
        )
        SELECT DISTINCT ON (chunk_id) *
        FROM (
            SELECT * FROM vector_hits
            UNION ALL
            SELECT * FROM fts_hits
        ) combined
        ORDER BY chunk_id, cosine_sim DESC
        LIMIT %(top_k)s
    """
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, {"vector": query_vector, "query": query_text, "top_k": top_k})
            return cur.fetchall()
    finally:
        conn.close()
