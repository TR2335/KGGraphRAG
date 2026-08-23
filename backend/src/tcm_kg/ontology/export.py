"""JSON Schema 导出（A8.4 自检产物）。"""

from typing import Any

from tcm_kg.ontology.entities import ENTITY_MODELS
from tcm_kg.ontology.relations import RELATION_MODELS


def export_json_schemas() -> dict[str, Any]:
    """导出全部实体/关系模型的 JSON Schema。

    键：实体为 Label（如 "Herb"），关系为类名（如 "ComposedOf"）。
    用途：C4 LLM 结构化抽取注入 schema、schema 漂移比对。
    """
    schemas: dict[str, Any] = {}
    for label, entity_model in ENTITY_MODELS.items():
        schemas[label.value] = entity_model.model_json_schema()
    for name, relation_model in RELATION_MODELS.items():
        schemas[name] = relation_model.model_json_schema()
    return schemas
