"""Provenance 四元组（ontology-design.md §5）：所有节点与关系统一携带。"""

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field

from tcm_kg.ontology.enums import ProvenanceMethod


class Provenance(BaseModel):
    """出处与置信度。

    - source_id 指向 Source 节点，加载时同步建立 FROM_SOURCE 关系；
    - confidence 约定见 ProvenanceMethod 文档字符串；
    - 同一事实多源冲突时保留全部边并在边属性记录各源，展示层按 confidence 排序。
    """

    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(
        min_length=1,
        description="指向 Source 节点（同步建立 FROM_SOURCE 关系）",
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="置信度 0-1：curated=1.0 / db_import=0.95 / llm_extract=模型自评",
    )
    extracted_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="入库时间（UTC）",
    )
    method: ProvenanceMethod = Field(description="获取方式")
