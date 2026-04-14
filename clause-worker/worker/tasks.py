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

# source_type별 RRF 가중치 (법률 > 판례 > 시행령 순)
SOURCE_TYPE_WEIGHTS = {
    "law": 1.5,
    "enforcement_decree": 1.3,
    "precedent": 1.4,
}

FTS_WEIGHT = 0.4
VEC_WEIGHT = 0.6
RRF_K = 60


@celery_app.task(name="clause.search", bind=True, max_retries=2)
def search(self, clause_text: str) -> list[dict]:
    """
    1. embed_query로 쿼리 벡터 생성 (GPU)
    2. FTS + pgvector 각각 검색 후 RRF로 결합 (source_type 가중치 적용)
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
        rows = _hybrid_search_rrf(query_vector, clause_text, settings.RETRIEVAL_TOP_K)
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
    FTS + Vector 결과를 RRF로 결합 후 source_type 가중치 적용.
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

    # source_type 가중치 적용
    weighted_scores: dict[int, float] = {}
    for cid, rrf in rrf_scores.items():
        doc_type = all_chunks[cid]["doc_type"]
        weight = SOURCE_TYPE_WEIGHTS.get(doc_type, 1.0)
        weighted_scores[cid] = rrf * weight

    # 정렬 후 top_k 반환
    sorted_ids = sorted(weighted_scores, key=lambda x: weighted_scores[x], reverse=True)

    return [all_chunks[cid] for cid in sorted_ids[:top_k]]
