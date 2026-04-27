"""
GPU 추론 모델 싱글톤.
worker 프로세스 시작 시 한 번만 로드.
"""
from functools import lru_cache

import torch
from sentence_transformers import SentenceTransformer, CrossEncoder

from worker.config import get_settings


def _dtype() -> torch.dtype:
    return torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float32


@lru_cache(maxsize=1)
def get_embed_model() -> SentenceTransformer:
    settings = get_settings()
    return SentenceTransformer(
        settings.EMBED_MODEL,
        model_kwargs={"torch_dtype": _dtype()},
    )


@lru_cache(maxsize=1)
def get_reranker_model() -> CrossEncoder:
    settings = get_settings()
    return CrossEncoder(
        settings.RERANKER_MODEL,
        automodel_args={"torch_dtype": _dtype()},
    )


def embed_queries(texts: list[str]) -> list[list[float]]:
    """여러 쿼리 텍스트를 배치로 임베딩. GPU forward pass 1회."""
    model = get_embed_model()
    vectors = model.encode(
        [f"query: {t}" for t in texts],
        normalize_embeddings=True,
    )
    return vectors.tolist()


def rerank_batch(queries_passages: list[tuple[str, list[str]]]) -> list[list[float]]:
    """
    여러 (query, passages) 쌍을 배치로 rerank. GPU forward pass 1회.

    반환값: 입력 순서와 동일한 list[list[float]]
    """
    model = get_reranker_model()
    all_pairs: list[list[str]] = []
    offsets: list[tuple[int, int]] = []

    for query, passages in queries_passages:
        offsets.append((len(all_pairs), len(passages)))
        all_pairs.extend([query, p] for p in passages)

    if not all_pairs:
        return [[] for _ in queries_passages]

    all_scores: list[float] = model.predict(all_pairs).tolist()
    return [all_scores[start : start + length] for start, length in offsets]
