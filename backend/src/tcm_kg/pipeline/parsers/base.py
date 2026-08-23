"""SourceParser 抽象（C3.1）：统一中间格式与隔离机制。

中间格式（JSONL 每行一个 envelope）：
    {"kind": "entity",    "label": "Herb",        "record": {...}}
    {"kind": "relation",  "type": "COMPOSED_OF",  "record": {...}}
    {"kind": "quarantine","source": "...",        "reason": "...", "raw": {...}}

- entity/relation 的 record 来自 A8 本体模型 model_dump(mode="json")，
  构造即校验（Pydantic），校验失败的原始行进隔离清单（C3 验收：100% 通过才入库）；
- 每个 parser 首条输出自身的 Source 实体（FROM_SOURCE 由加载器补建）；
- provenance 约定：db_import=0.95 / curated=1.0（enums.ProvenanceMethod 文档）。
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator
from typing import Any, ClassVar, cast

import pandas as pd
from pydantic import ValidationError

from tcm_kg.ontology import (
    EntityBase,
    EntityType,
    Provenance,
    ProvenanceMethod,
    RelationBase,
    Source,
    SourceType,
)

Envelope = dict[str, Any]


def entity_envelope(model: EntityBase) -> Envelope:
    """实体 → envelope（label 用于加载器选择 MERGE 目标 Label）。"""
    return {"kind": "entity", "label": model.LABEL.value, "record": model.model_dump(mode="json")}


def relation_envelope(model: RelationBase) -> Envelope:
    """关系 → envelope（type 为 Cypher 边类型）。"""
    return {
        "kind": "relation",
        "type": type(model).RELATION_TYPE,
        "record": model.model_dump(mode="json"),
    }


def quarantine_envelope(source_id: str, reason: str, raw: object) -> Envelope:
    """校验失败的原始行 → 隔离 envelope（不阻断整体解析）。"""
    return {"kind": "quarantine", "source": source_id, "reason": reason[:500], "raw": raw}


class SourceParser(ABC):
    """一个冷启动数据源的解析器。

    子类约定：
    - source_id 即 Provenance.source_id（指向 Source 节点）；
    - parse() 为生成器，逐行产出 envelope；行级 ValidationError 自行捕获为
      quarantine envelope，不得让单行坏数据中断整源解析。
    """

    source_id: ClassVar[str]
    source_name: ClassVar[str]
    source_type: ClassVar[SourceType] = SourceType.DATABASE
    citation: ClassVar[str | None] = None
    license_note: ClassVar[str | None] = None

    @abstractmethod
    def parse(self, raw_dir: Any) -> Iterator[Envelope]:
        """产出 envelope 流（首个应为 source_entity）。"""

    def source_entity(self) -> Source:
        """本源的 Source 节点（答案溯源与引用义务依据）。"""
        return Source(
            name=self.source_name,
            type=self.source_type,
            citation=self.citation,
            license=self.license_note,
            provenance=self._prov(),
        )

    def _prov(
        self,
        method: ProvenanceMethod = ProvenanceMethod.DB_IMPORT,
        confidence: float = 0.95,
    ) -> Provenance:
        return Provenance(source_id=self.source_id, confidence=confidence, method=method)


def iter_safe(
    source_id: str,
    rows: Iterable[dict[str, Any]],
    convert: Callable[[dict[str, Any]], Iterable[Envelope]],
) -> Iterator[Envelope]:
    """逐行安全转换：ValidationError → quarantine，坏行不中断。"""
    for raw_row in rows:
        try:
            yield from convert(raw_row)
        except ValidationError as exc:
            yield quarantine_envelope(source_id, str(exc), raw_row)


def records(df: "pd.DataFrame") -> list[dict[str, Any]]:
    """DataFrame → 行 dict 列表（NaN→None；类型归一供 iter_safe 消费）。"""
    cleaned = df.where(pd.notna(df), None)
    return cast("list[dict[str, Any]]", cleaned.to_dict("records"))


def herboname(name: str) -> dict[str, Any]:
    """NodeRef 便捷构造（start/end 的 record 片段）。"""
    return {"label": EntityType.HERB.value, "name": name}
