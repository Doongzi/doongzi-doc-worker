"""
clause-worker는 SQLAlchemy ORM 없이 psycopg2 직접 쿼리 사용.
이 파일은 task 반환값 타입 힌트용 dataclass만 정의.
"""
from dataclasses import dataclass


@dataclass
class ChunkResult:
    chunk_id: int
    source_document_id: int
    title: str
    doc_type: str
    chunk_index: int
    content: str
    score: float  # reranker 점수
