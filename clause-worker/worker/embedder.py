"""
GPU 추론 모델 싱글톤.
worker 프로세스 시작 시 한 번만 로드.
"""
from functools import lru_cache

from sentence_transformers import SentenceTransformer, CrossEncoder

from worker.config import get_settings


@lru_cache(maxsize=1)
def get_embed_model() -> SentenceTransformer:
    settings = get_settings()
    return SentenceTransformer(settings.EMBED_MODEL)


@lru_cache(maxsize=1)
def get_reranker_model() -> CrossEncoder:
    settings = get_settings()
    return CrossEncoder(settings.RERANKER_MODEL)


def embed_query(text: str) -> list[float]:
    """단일 쿼리 텍스트를 임베딩 벡터로 변환."""
    model = get_embed_model()
    # multilingual-e5는 "query: " prefix 필요
    vector = model.encode(f"query: {text}", normalize_embeddings=True)
    return vector.tolist()


def rerank(query: str, passages: list[str]) -> list[float]:
    """쿼리-패시지 쌍의 relevance 점수 반환."""
    model = get_reranker_model()
    pairs = [[query, p] for p in passages]
    scores = model.predict(pairs)
    return scores.tolist()
