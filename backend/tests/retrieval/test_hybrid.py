"""混合检索（HybridRetriever + RRF + AgentTools 三路召回）单测。"""

from __future__ import annotations

from typing import Any

import numpy as np

from tcm_kg.agent.tools import AgentTools
from tcm_kg.api.contracts import Evidence
from tcm_kg.retrieval.hybrid import HybridRetriever, reciprocal_rank_fusion, rows_to_evidence


class FakeEmbedder:
    dim = 4

    def encode(self, texts: list[str]) -> np.ndarray:
        return np.ones((len(texts), self.dim), dtype=np.float32) * 0.5


class FakeHybridRepo:
    def __init__(self) -> None:
        self.fulltext_called = False
        self.vector_called = False

    def run(self, query: str, **_params: Any) -> list[dict[str, Any]]:
        if "-[r]-(m)" in query:
            return [{"label": "Effect", "name": "补气固表", "relation": "HAS_EFFECT"}]
        return []

    def fulltext_search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        self.fulltext_called = True
        return [
            {"label": "Herb", "name": "黄芪", "text": "补气固表", "source_id": "src-nmm"},
            {"label": "Herb", "name": "人参", "text": "大补元气", "source_id": "src-nmm"},
        ][:limit]

    def vector_search(
        self, embedding: list[float], *, labels: tuple[str, ...] | None = None, limit: int = 10
    ) -> list[dict[str, Any]]:
        self.vector_called = True
        assert len(embedding) == 4
        return [
            {"label": "Herb", "name": "人参", "text": "大补元气", "source_id": "src-nmm"},
            {
                "label": "Formula",
                "name": "补中益气汤",
                "text": "补中益气",
                "source_id": "src-openkg",
            },
        ][:limit]


def test_rrf_boosts_consensus_item() -> None:
    e1 = Evidence(evidence_id="entity:Herb:黄芪", text="黄芪")
    e2 = Evidence(evidence_id="entity:Herb:人参", text="人参")
    e3 = Evidence(evidence_id="entity:Herb:白术", text="白术")
    fused = reciprocal_rank_fusion([[e1, e2], [e2, e3]], k=60, limit=3)
    # 人参出现在两路排序中，RRF 累加后应跃居第一
    assert fused[0].evidence_id == "entity:Herb:人参"
    assert fused[0].score is not None and fused[0].score > (fused[1].score or 0.0)


def test_hybrid_retriever_combines_three_channels() -> None:
    lex = lambda _q, _n: [Evidence(evidence_id="a", text="A")]  # noqa: E731
    vec = lambda _q, _n: [Evidence(evidence_id="b", text="B"), Evidence(evidence_id="a", text="A")]  # noqa: E731
    grp = lambda _q, _n: [Evidence(evidence_id="c", text="C")]  # noqa: E731
    retriever = HybridRetriever(lexical=lex, vector=vec, graph=grp)
    results = retriever.search("补气", limit=5)
    assert results[0].evidence_id == "a"
    assert {r.evidence_id for r in results} == {"a", "b", "c"}


def test_agent_tools_wires_hybrid_retriever_all_channels() -> None:
    repo = FakeHybridRepo()
    tools = AgentTools(repo, embedder=FakeEmbedder())
    evs = tools.search_evidence("补气", limit=5)
    assert repo.fulltext_called is True
    assert repo.vector_called is True
    ids = [e.evidence_id for e in evs]
    # HybridReranker 对精准命中"补气"的 Effect 提权，同时保留双路召回的 Herb:人参
    assert ids[0] == "entity:Effect:补气固表"
    assert "entity:Herb:人参" in ids
    assert "entity:Formula:补中益气汤" in ids


def test_rows_to_evidence_relation_vs_entity() -> None:
    evs = rows_to_evidence(
        [
            {"label": "Herb", "name": "黄芪"},
            {"label": "Effect", "name": "补气", "relation": "HAS_EFFECT"},
        ]
    )
    assert evs[0].evidence_type == "entity"
    assert evs[1].evidence_type == "relation"
