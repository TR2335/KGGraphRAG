# ====================================================================
# 文件：reindex.py
# 用途：数据管线向量索引构建（C10）——实体语义卡拼装 + bge-m3 批量编码 + Neo4j HNSW 写回
# 所属层级：tcm_kg.pipeline 索引层（CLI `tcm reindex` 实现）
# 核心功能：
#   1. build_entity_text_card：将实体规范名/别名/性味归经/功效拼装为检索语义卡
#   2. reindex_graph：从 Neo4j 拉取核心实体 → Embedder 批量归一化编码 → UNWIND 写回节点属性
# ====================================================================

"""C10 向量索引构建：实体语义卡 → bge-m3 嵌入 → Neo4j HNSW 写回。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Protocol

from tcm_kg.core.logging import get_logger
from tcm_kg.graphdb.repo import VECTOR_INDEX_BY_LABEL
from tcm_kg.pipeline.embedding import Embedder

logger = get_logger(__name__)


class ReindexRepo(Protocol):
    """reindex 所需的最小仓储协议（Neo4jRepo 实现；测试可注入 Fake）。"""

    def fetch_indexable_entities(
        self, labels: tuple[str, ...] | None = None
    ) -> list[dict[str, Any]]: ...

    def upsert_embeddings(
        self, label: str, items: list[dict[str, Any]], batch_size: int = 500
    ) -> int: ...


@dataclass
class ReindexStats:
    """向量重建统计结果。"""

    total_indexed: int = 0
    by_label: dict[str, int] = field(default_factory=dict)
    dim: int = 1024


def build_entity_text_card(row: dict[str, Any]) -> str:
    """将实体多维属性拼接为紧凑语义卡文本，供向量嵌入与检索摘要使用。"""
    label = str(row.get("label") or "")
    name = str(row.get("name") or "").strip()
    parts: list[str] = [f"{label}:{name}" if label else name]
    aliases = [str(a).strip() for a in (row.get("aliases") or []) if str(a).strip()]
    if aliases:
        parts.append(f"别名：{'、'.join(aliases[:8])}")
    if row.get("pinyin"):
        parts.append(f"拼音：{row['pinyin']}")
    if row.get("nature"):
        parts.append(f"药性：{row['nature']}")
    flavors = [str(f).strip() for f in (row.get("flavors") or []) if str(f).strip()]
    if flavors:
        parts.append(f"药味：{'、'.join(flavors)}")
    meridians = [str(m).strip() for m in (row.get("meridians") or []) if str(m).strip()]
    if meridians:
        parts.append(f"归经：{'、'.join(meridians)}")
    effects = [str(e).strip() for e in (row.get("effects") or []) if str(e).strip()]
    if effects:
        parts.append(f"功效：{'、'.join(effects[:10])}")
    if row.get("efficacy"):
        parts.append(f"功用：{str(row['efficacy'])[:160]}")
    return "；".join(parts)


def reindex_graph(
    repo: ReindexRepo,
    embedder: Embedder,
    *,
    labels: tuple[str, ...] | None = None,
    encode_batch_size: int = 64,
    write_batch_size: int = 500,
) -> ReindexStats:
    """批量构建并写回节点向量属性（供 Neo4j HNSW 向量索引使用）。"""
    target_labels = labels or tuple(VECTOR_INDEX_BY_LABEL.keys())
    rows = repo.fetch_indexable_entities(target_labels)
    stats = ReindexStats(dim=embedder.dim)
    if not rows:
        return stats

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        label = str(row.get("label") or "")
        name = str(row.get("name") or "")
        if label and name:
            grouped[label].append(row)

    for label, label_rows in grouped.items():
        texts = [build_entity_text_card(r) for r in label_rows]
        items: list[dict[str, Any]] = []
        for start in range(0, len(texts), encode_batch_size):
            batch_texts = texts[start : start + encode_batch_size]
            batch_rows = label_rows[start : start + encode_batch_size]
            vectors = embedder.encode(batch_texts)
            for row, text, vec in zip(batch_rows, batch_texts, vectors, strict=True):
                items.append(
                    {
                        "name": str(row["name"]),
                        "text": text,
                        "embedding": [float(v) for v in vec.tolist()],
                    }
                )
        updated = repo.upsert_embeddings(label, items, batch_size=write_batch_size)
        stats.by_label[label] = updated
        stats.total_indexed += updated

    logger.info("reindex_done", total=stats.total_indexed, by_label=stats.by_label)
    return stats


__all__ = ["ReindexRepo", "ReindexStats", "build_entity_text_card", "reindex_graph"]
