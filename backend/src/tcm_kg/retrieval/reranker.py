# ===================================================================
# 文件：reranker.py
# 用途：混合检索精排层（Reranker 协议 + 零依赖 HybridReranker + 可选 bge-reranker-v2-m3）
# 所属层级：retrieval 层（紧接 RRF 粗排之后，提升 Top-K 证据信噪比）
# ===================================================================

"""混合检索精排层：RRF 粗排 → 词面/实体/溯源/交叉编码精排。"""

from __future__ import annotations

import math
from typing import Protocol

from tcm_kg.api.contracts import Evidence

_TRUSTED_SOURCES: frozenset[str] = frozenset(
    {"src-curator-v0", "src-nmm", "src-openkg", "src-gbt15657"}
)


def _cjk_bigrams(text: str) -> set[str]:
    cleaned = "".join(ch.lower() for ch in text if ch.isalnum())
    if len(cleaned) <= 1:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


class Reranker(Protocol):
    """检索精排器协议：接收候选证据列表，返回按相关度降序的 Top-K。"""

    def rerank(
        self, query: str, candidates: list[Evidence], *, top_k: int = 10
    ) -> list[Evidence]: ...


class HybridReranker:
    """零外部重依赖的确定性精排器（RRF 先验 + 精确实体命中 + CJK Bigram 重合 + 权威溯源加权）。"""

    def rerank(
        self, query: str, candidates: list[Evidence], *, top_k: int = 10
    ) -> list[Evidence]:
        if not candidates:
            return []
        safe_k = max(1, top_k)
        q_norm = query.strip().lower()
        q_grams = _cjk_bigrams(q_norm)
        max_prior = max((float(c.score or 0.0) for c in candidates), default=0.0)

        scored: list[tuple[float, Evidence]] = []
        for ev in candidates:
            prior = (float(ev.score or 0.0) / max_prior) if max_prior > 0 else 0.0
            name = (ev.entity_name or "").strip().lower()
            exact_hit = 1.0 if (name and (name in q_norm or q_norm in name)) else 0.0
            doc_grams = _cjk_bigrams(f"{ev.entity_name or ''} {ev.text}")
            overlap = (
                len(q_grams & doc_grams) / max(1, len(q_grams))
                if q_grams and doc_grams
                else 0.0
            )
            source_bonus = (
                1.0
                if (ev.source_id in _TRUSTED_SOURCES or ev.evidence_type == "source")
                else 0.4
            )
            final_score = min(
                1.0,
                max(
                    0.0,
                    0.45 * prior + 0.25 * exact_hit + 0.20 * overlap + 0.10 * source_bonus,
                ),
            )
            scored.append((round(final_score, 4), ev))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [ev.model_copy(update={"score": score}) for score, ev in scored[:safe_k]]


class BgeReranker:
    """可选交叉编码精排器（BAAI/bge-reranker-v2-m3，GPU/pipeline 依赖就绪时启用）。"""

    def __init__(self, model_name: str = "BAAI/bge-reranker-v2-m3", use_fp16: bool = False) -> None:
        from FlagEmbedding import FlagReranker  # type: ignore[import-untyped]

        self._model = FlagReranker(model_name, use_fp16=use_fp16)

    def rerank(
        self, query: str, candidates: list[Evidence], *, top_k: int = 10
    ) -> list[Evidence]:
        if not candidates:
            return []
        pairs = [[query, f"{ev.entity_name or ''} {ev.text}".strip()] for ev in candidates]
        raw_scores = self._model.compute_score(pairs)
        scores = [float(raw_scores)] if isinstance(raw_scores, (int, float)) else [
            float(s) for s in raw_scores
        ]
        # Sigmoid 归一化到 [0, 1] 符合 Evidence.score 契约
        scored = [
            (round(1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, s)))), 4), ev)
            for s, ev in zip(scores, candidates, strict=True)
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        return [ev.model_copy(update={"score": score}) for score, ev in scored[: max(1, top_k)]]


__all__ = ["BgeReranker", "HybridReranker", "Reranker"]
