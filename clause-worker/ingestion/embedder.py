"""
rag.chunk → rag.chunk_embedding 임베딩 생성 및 저장.
search_path=rag 이므로 테이블명에 prefix 없음.
"""
from psycopg2.extras import execute_values
from sentence_transformers import SentenceTransformer

from worker.config import get_settings
from worker.db import get_connection, release_connection

BATCH_SIZE = 32


def fetch_unembedded_chunks() -> list[dict]:
    """chunk_embedding이 없는 chunk 조회"""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT c.id, c.content
                FROM chunk c
                LEFT JOIN chunk_embedding ce ON ce.chunk_id = c.id
                WHERE ce.id IS NULL
                ORDER BY c.id
            """)
            return list(cur.fetchall())
    finally:
        release_connection(conn)


def save_embeddings(pairs: list[tuple[int, list[float]]]) -> None:
    """(chunk_id, vector) 쌍을 chunk_embedding에 일괄 저장"""
    conn = get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                execute_values(
                    cur,
                    "INSERT INTO chunk_embedding (chunk_id, embedding) VALUES %s",
                    [(chunk_id, str(vector)) for chunk_id, vector in pairs],
                )
    finally:
        release_connection(conn)


def run() -> None:
    chunks = fetch_unembedded_chunks()
    if not chunks:
        print("임베딩할 chunk 없음 (모두 완료)")
        return

    print(f"임베딩 대상: {len(chunks)}개 chunk")

    settings = get_settings()
    model = SentenceTransformer(settings.EMBED_MODEL)
    print(f"모델 로딩 완료: {settings.EMBED_MODEL}")

    total = len(chunks)
    for start in range(0, total, BATCH_SIZE):
        batch = chunks[start : start + BATCH_SIZE]
        # e5 모델은 문서(passage)에 "passage: " prefix 필요
        texts = [f"passage: {c['content']}" for c in batch]
        vectors = model.encode(texts, normalize_embeddings=True, show_progress_bar=False).tolist()
        save_embeddings([(c["id"], v) for c, v in zip(batch, vectors)])
        print(f"  {min(start + BATCH_SIZE, total)}/{total} 완료", end="\r")

    print(f"\n✅ 임베딩 완료: {total}개")


if __name__ == "__main__":
    run()
