-- clause-worker RAG 스키마
-- PostgreSQL + pgvector

CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS rag;

-- 원본 문서 (법령, 판례 등)
CREATE TABLE IF NOT EXISTS rag.source_document (
    id          SERIAL PRIMARY KEY,
    title        TEXT        NOT NULL,
    doc_type     VARCHAR(50) NOT NULL,  -- 'law', 'enforcement_decree', 'precedent'
    content      TEXT        NOT NULL,
    content_hash VARCHAR(64) NOT NULL UNIQUE,  -- SHA-256 (중복 적재 방지)
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 청크 (문단/조항 단위)
CREATE TABLE IF NOT EXISTS rag.chunk (
    id                  SERIAL PRIMARY KEY,
    source_document_id  INT  NOT NULL REFERENCES rag.source_document(id) ON DELETE CASCADE,
    chunk_index         INT  NOT NULL,
    content             TEXT NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rag_chunk_source_document_id_idx
    ON rag.chunk(source_document_id);

-- 전문 검색 인덱스 (한국어 full-text search)
CREATE INDEX IF NOT EXISTS rag_chunk_content_fts_idx
    ON rag.chunk USING gin(to_tsvector('simple', content));

-- 청크 임베딩 (multilingual-e5-large: 1024차원)
CREATE TABLE IF NOT EXISTS rag.chunk_embedding (
    id          SERIAL PRIMARY KEY,
    chunk_id    INT NOT NULL REFERENCES rag.chunk(id) ON DELETE CASCADE,
    embedding   vector(1024) NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rag_chunk_embedding_chunk_id_idx
    ON rag.chunk_embedding(chunk_id);

-- pgvector HNSW 인덱스 (cosine similarity)
CREATE INDEX IF NOT EXISTS rag_chunk_embedding_hnsw_idx
    ON rag.chunk_embedding USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
