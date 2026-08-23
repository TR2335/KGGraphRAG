"""tcm_kg.ontology —— 本体 Pydantic 模型（单一事实源代码化，A8）。

与 docs/ontology-design.md 零偏差；schema 变更流程：先改文档 → bump VERSION →
迁移脚本 → 质检回归（ontology-design.md §6）。
"""

from pathlib import Path
from typing import Final

from tcm_kg.ontology.entities import (
    ENTITY_MODELS,
    Category,
    Component,
    DiseaseTCM,
    DiseaseWM,
    Effect,
    EntityBase,
    EntityType,
    Formula,
    Herb,
    Pattern,
    Source,
    SymptomTCM,
    SymptomWM,
    TreatmentMethod,
)
from tcm_kg.ontology.enums import (
    ContraType,
    DosageForm,
    DoseUnit,
    Flavor,
    FormulaRole,
    FormulaType,
    Meridian,
    Nature,
    PatternCategory,
    PregnancyLevel,
    ProvenanceMethod,
    SafetyLevel,
    SourceType,
    SynonymType,
    Toxicity,
)
from tcm_kg.ontology.export import export_json_schemas
from tcm_kg.ontology.provenance import Provenance
from tcm_kg.ontology.relations import (
    ACTIVE_RELATION_TYPES,
    DEPRECATED_RELATION_TYPES,
    PREGNANCY_CATEGORY_NAME,
    RELATION_MODELS,
    AliasedIn,
    AllaysSymptom,
    BelongsTo,
    ComposedOf,
    ContainedIn,
    ContraindicatedWith,
    CorrespondsToDisease,
    CorrespondsToSymptom,
    FromSource,
    HasEffect,
    HasSymptom,
    IndicatesMethod,
    Manifests,
    NodeRef,
    PregnancyContra,
    ProcessedFrom,
    RelationBase,
    Restrains,
    SynergisticWith,
    TreatsDisease,
    TreatsPattern,
)

ONTOLOGY_VERSION: Final[str] = (
    (Path(__file__).parent / "VERSION").read_text(encoding="utf-8").strip()
)
"""本体 semver 版本（与 ontology-design.md 修订记录同步；M0 冻结后升 1.0）。"""

__all__ = [
    "ONTOLOGY_VERSION",
    # 实体
    "ENTITY_MODELS",
    "EntityBase",
    "EntityType",
    "Herb",
    "Formula",
    "DiseaseTCM",
    "Pattern",
    "SymptomTCM",
    "DiseaseWM",
    "SymptomWM",
    "TreatmentMethod",
    "Effect",
    "Component",
    "Source",
    "Category",
    # 关系
    "RELATION_MODELS",
    "ACTIVE_RELATION_TYPES",
    "DEPRECATED_RELATION_TYPES",
    "RelationBase",
    "NodeRef",
    "PREGNANCY_CATEGORY_NAME",
    "ComposedOf",
    "HasEffect",
    "TreatsPattern",
    "TreatsDisease",
    "IndicatesMethod",
    "HasSymptom",
    "AllaysSymptom",
    "CorrespondsToDisease",
    "CorrespondsToSymptom",
    "ContraindicatedWith",
    "PregnancyContra",
    "SynergisticWith",
    "Restrains",
    "ProcessedFrom",
    "BelongsTo",
    "FromSource",
    "ContainedIn",
    "Manifests",
    "AliasedIn",
    # 枚举
    "Nature",
    "Flavor",
    "Meridian",
    "Toxicity",
    "SafetyLevel",
    "PregnancyLevel",
    "FormulaRole",
    "FormulaType",
    "DosageForm",
    "DoseUnit",
    "SynonymType",
    "ContraType",
    "PatternCategory",
    "SourceType",
    "ProvenanceMethod",
    # 其他
    "Provenance",
    "export_json_schemas",
]
