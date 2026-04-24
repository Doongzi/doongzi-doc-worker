"""
파싱된 문서를 rag.source_document + rag.chunk에 저장.
search_path=rag 이므로 테이블명에 prefix 없음.
"""
from psycopg2.extras import execute_values

from worker.db import get_connection, release_connection
from ingestion.parser import ParsedDocument


def load_document(doc: ParsedDocument) -> tuple[int, list[int]]:
    """
    Returns: (source_document_id, [chunk_id, ...])
    content_hash 기준 중복 적재 방지.
    """
    conn = get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                # 중복 확인
                cur.execute(
                    "SELECT id FROM source_document WHERE content_hash = %s",
                    (doc.content_hash,),
                )
                row = cur.fetchone()
                if row:
                    print(f"  ⏭  이미 적재됨: {doc.file_name}")
                    cur.execute(
                        "SELECT id FROM chunk WHERE source_document_id = %s ORDER BY chunk_index",
                        (row["id"],),
                    )
                    return row["id"], [r["id"] for r in cur.fetchall()]

                # source_document 저장
                cur.execute(
                    """
                    INSERT INTO source_document (title, doc_type, content, content_hash)
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (doc.title, doc.doc_type, doc.content, doc.content_hash),
                )
                document_id: int = cur.fetchone()["id"]

                # chunk 일괄 저장
                execute_values(
                    cur,
                    """
                    INSERT INTO chunk (source_document_id, chunk_index, content)
                    VALUES %s
                    RETURNING id
                    """,
                    [(document_id, c.chunk_index, c.content) for c in doc.chunks],
                )
                chunk_ids = [r["id"] for r in cur.fetchall()]

        print(f"  ✅ 저장 완료: {doc.file_name} ({len(chunk_ids)}개 chunk)")
        return document_id, chunk_ids

    finally:
        release_connection(conn)
