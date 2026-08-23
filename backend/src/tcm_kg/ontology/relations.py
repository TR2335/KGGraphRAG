"""20 种关系的 Pydantic 模型（ontology-design.md §3 零偏差）。

- 每个关系类携带 RELATION_TYPE（Cypher 中的边类型）与定义域/值域（START_LABELS/
  END_LABELS），构造时强制校验（§1 语义严格原则）。
- 各关系边属性中的 confidence 即 provenance.confidence（§5 统一四元组），不重复建模。
- CORRESPONDS_TO 在文档中为两行（疾病映射/症状映射），此处拆为两个类、共享同一
  RELATION_TYPE，便于类型化校验与 Cypher 复用。
- HAS_INGREDIENT_ROLE 已弃用（并入 COMPOSED_OF.role，§3.2）。
- 基数约束（如 PROCESSED_FROM 为 N:1）属跨实例约束，由加载器（C9）与质检（D1/D2）
  保证，不在单条记录校验范围。
"""

from typing import ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tcm_kg.ontology.entities import EntityType
from tcm_kg.ontology.enums import ContraType, DoseUnit, FormulaRole, PregnancyLevel, SynonymType
from tcm_kg.ontology.provenance import Provenance

PREGNANCY_CATEGORY_NAME: str = "妊娠禁忌"
"""PREGNANCY_CONTRA 边的目标 Category 节点名（§3：双轨建模——属性 + 可查询边）。"""


class NodeRef(BaseModel):
    """节点引用：一条边的起点/终点（label + 规范名）。"""

    model_config = ConfigDict(extra="forbid")

    label: EntityType
    name: str = Field(min_length=1)


class RelationBase(BaseModel):
    """关系公共基类：起止节点 + provenance + 定义域/值域校验。"""

    model_config = ConfigDict(extra="forbid")

    RELATION_TYPE: ClassVar[str] = ""
    START_LABELS: ClassVar[frozenset[EntityType]] = frozenset()
    END_LABELS: ClassVar[frozenset[EntityType]] = frozenset()

    start: NodeRef
    end: NodeRef
    provenance: Provenance

    @model_validator(mode="after")
    def _validate_domain_range(self) -> Self:
        if self.START_LABELS and self.start.label not in self.START_LABELS:
            raise ValueError(
                f"{type(self).RELATION_TYPE} 定义域违规：起点 {self.start.label.value} 不在 "
                f"{_labels_repr(self.START_LABELS)} 中"
            )
        if self.END_LABELS and self.end.label not in self.END_LABELS:
            raise ValueError(
                f"{type(self).RELATION_TYPE} 值域违规：终点 {self.end.label.value} 不在 "
                f"{_labels_repr(self.END_LABELS)} 中"
            )
        return self


def _labels_repr(labels: frozenset[EntityType]) -> str:
    return " | ".join(sorted(label.value for label in labels))


class ComposedOf(RelationBase):
    """COMPOSED_OF：Formula → Herb（方剂组成，剂量与角色）。"""

    RELATION_TYPE = "COMPOSED_OF"
    START_LABELS = frozenset({EntityType.FORMULA})
    END_LABELS = frozenset({EntityType.HERB})

    dose: float | None = Field(default=None, gt=0, description="折算后剂量（1钱≈3g/1两≈30g，D2）")
    unit: DoseUnit | None = Field(default=None, description="剂量单位")
    raw_dose: str | None = Field(default=None, description="古典单位原文，如 三两")
    role: FormulaRole | None = Field(default=None, description="君/臣/佐/使")


class HasEffect(RelationBase):
    """HAS_EFFECT：Herb/Formula → Effect（具有功效）。"""

    RELATION_TYPE = "HAS_EFFECT"
    START_LABELS = frozenset({EntityType.HERB, EntityType.FORMULA})
    END_LABELS = frozenset({EntityType.EFFECT})

    source_text: str | None = Field(default=None, description="原文依据")


class TreatsPattern(RelationBase):
    """TREATS_PATTERN：Formula/Herb → Pattern（主治证候，辨证论治核心链路）。"""

    RELATION_TYPE = "TREATS_PATTERN"
    START_LABELS = frozenset({EntityType.FORMULA, EntityType.HERB})
    END_LABELS = frozenset({EntityType.PATTERN})


class TreatsDisease(RelationBase):
    """TREATS_DISEASE：Formula/Herb → DiseaseTCM（主治中医疾病）。"""

    RELATION_TYPE = "TREATS_DISEASE"
    START_LABELS = frozenset({EntityType.FORMULA, EntityType.HERB})
    END_LABELS = frozenset({EntityType.DISEASE_TCM})


class IndicatesMethod(RelationBase):
    """INDICATES_METHOD：Formula → TreatmentMethod（体现治法）。"""

    RELATION_TYPE = "INDICATES_METHOD"
    START_LABELS = frozenset({EntityType.FORMULA})
    END_LABELS = frozenset({EntityType.TREATMENT_METHOD})


class HasSymptom(RelationBase):
    """HAS_SYMPTOM：Pattern/DiseaseTCM → SymptomTCM（证/病表现为症状）。

    is_primary 依据 GB/T 16751.2 主症/次症诊断标准（辨证加权用，ADR-012）。
    """

    RELATION_TYPE = "HAS_SYMPTOM"
    START_LABELS = frozenset({EntityType.PATTERN, EntityType.DISEASE_TCM})
    END_LABELS = frozenset({EntityType.SYMPTOM_TCM})

    is_primary: bool = Field(default=False, description="是否主症（GB/T 16751.2）")


class AllaysSymptom(RelationBase):
    """ALLAYS_SYMPTOM：Formula/Herb → SymptomTCM（缓解症状）。"""

    RELATION_TYPE = "ALLAYS_SYMPTOM"
    START_LABELS = frozenset({EntityType.FORMULA, EntityType.HERB})
    END_LABELS = frozenset({EntityType.SYMPTOM_TCM})


class CorrespondsToDisease(RelationBase):
    """CORRESPONDS_TO：DiseaseTCM → DiseaseWM（中西医疾病映射，ICD-11 双编码）。"""

    RELATION_TYPE = "CORRESPONDS_TO"
    START_LABELS = frozenset({EntityType.DISEASE_TCM})
    END_LABELS = frozenset({EntityType.DISEASE_WM})

    mapping_source: str | None = Field(default=None, description="映射来源，如 SymMap")


class CorrespondsToSymptom(RelationBase):
    """CORRESPONDS_TO：SymptomTCM → SymptomWM（中西医症状映射，SymMap）。"""

    RELATION_TYPE = "CORRESPONDS_TO"
    START_LABELS = frozenset({EntityType.SYMPTOM_TCM})
    END_LABELS = frozenset({EntityType.SYMPTOM_WM})

    mapping_source: str | None = Field(default=None, description="映射来源，如 SymMap")


class ContraindicatedWith(RelationBase):
    """CONTRAINDICATED_WITH：Herb → Herb（配伍禁忌，安全红线：十八反/十九畏）。"""

    RELATION_TYPE = "CONTRAINDICATED_WITH"
    START_LABELS = frozenset({EntityType.HERB})
    END_LABELS = frozenset({EntityType.HERB})

    type: ContraType = Field(description="十八反/十九畏")
    verse: str | None = Field(default=None, description="歌诀原文")


class PregnancyContra(RelationBase):
    """PREGNANCY_CONTRA：Herb → Category('妊娠禁忌')（妊娠禁/忌/慎，双轨建模）。"""

    RELATION_TYPE = "PREGNANCY_CONTRA"
    START_LABELS = frozenset({EntityType.HERB})
    END_LABELS = frozenset({EntityType.CATEGORY})

    level: PregnancyLevel = Field(description="禁用/忌用/慎用")

    @model_validator(mode="after")
    def _end_is_pregnancy_category(self) -> Self:
        if self.end.name != PREGNANCY_CATEGORY_NAME:
            raise ValueError(
                f"PREGNANCY_CONTRA 终点必须是名为 {PREGNANCY_CATEGORY_NAME!r} 的 Category 节点，"
                f"实际为 {self.end.name!r}"
            )
        return self


class SynergisticWith(RelationBase):
    """SYNERGISTIC_WITH：Herb → Herb（七情增效：相须/相使）。"""

    RELATION_TYPE = "SYNERGISTIC_WITH"
    START_LABELS = frozenset({EntityType.HERB})
    END_LABELS = frozenset({EntityType.HERB})

    type: Literal[SynonymType.MUTUAL_REINFORCEMENT, SynonymType.MUTUAL_ASSISTANCE] = Field(
        description="相须/相使"
    )


class Restrains(RelationBase):
    """RESTRAINS：Herb → Herb（七情制约：相畏/相杀）。"""

    RELATION_TYPE = "RESTRAINS"
    START_LABELS = frozenset({EntityType.HERB})
    END_LABELS = frozenset({EntityType.HERB})

    type: Literal[SynonymType.MUTUAL_RESTRAINT, SynonymType.MUTUAL_DETOXICATION] = Field(
        description="相畏/相杀"
    )


class ProcessedFrom(RelationBase):
    """PROCESSED_FROM：Herb → Herb（炮制品溯源，N:1，如 熟地黄→地黄，D1）。"""

    RELATION_TYPE = "PROCESSED_FROM"
    START_LABELS = frozenset({EntityType.HERB})
    END_LABELS = frozenset({EntityType.HERB})

    method: str | None = Field(default=None, description="炮制法")


class BelongsTo(RelationBase):
    """BELONGS_TO：Herb/Formula/Pattern/DiseaseTCM/Effect → Category（分类挂载）。"""

    RELATION_TYPE = "BELONGS_TO"
    START_LABELS = frozenset(
        {
            EntityType.HERB,
            EntityType.FORMULA,
            EntityType.PATTERN,
            EntityType.DISEASE_TCM,
            EntityType.EFFECT,
        }
    )
    END_LABELS = frozenset({EntityType.CATEGORY})


class FromSource(RelationBase):
    """FROM_SOURCE：除 Category/Source 外全部 → Source（知识出处，provenance 节点化）。

    §3.2 完备性检查："Source 只作为值域"——Source 自身不得作为起点。
    """

    RELATION_TYPE = "FROM_SOURCE"
    START_LABELS = frozenset(EntityType) - {EntityType.CATEGORY, EntityType.SOURCE}
    END_LABELS = frozenset({EntityType.SOURCE})


class ContainedIn(RelationBase):
    """CONTAINED_IN：Component → Herb（含有成分，二阶段）。"""

    RELATION_TYPE = "CONTAINED_IN"
    START_LABELS = frozenset({EntityType.COMPONENT})
    END_LABELS = frozenset({EntityType.HERB})

    content_reference: str | None = Field(default=None, description="含量文献依据")


class Manifests(RelationBase):
    """MANIFESTS：DiseaseWM → SymptomWM（西医疾病表现，SymMap）。"""

    RELATION_TYPE = "MANIFESTS"
    START_LABELS = frozenset({EntityType.DISEASE_WM})
    END_LABELS = frozenset({EntityType.SYMPTOM_WM})


class AliasedIn(RelationBase):
    """ALIASED_IN：Herb/Formula → Source（别名著录出处）。"""

    RELATION_TYPE = "ALIASED_IN"
    START_LABELS = frozenset({EntityType.HERB, EntityType.FORMULA})
    END_LABELS = frozenset({EntityType.SOURCE})


RelationModel = type[RelationBase]

_RELATION_CLASSES: tuple[RelationModel, ...] = (
    ComposedOf,
    HasEffect,
    TreatsPattern,
    TreatsDisease,
    IndicatesMethod,
    HasSymptom,
    AllaysSymptom,
    CorrespondsToDisease,
    CorrespondsToSymptom,
    ContraindicatedWith,
    PregnancyContra,
    SynergisticWith,
    Restrains,
    ProcessedFrom,
    BelongsTo,
    FromSource,
    ContainedIn,
    Manifests,
    AliasedIn,
)

RELATION_MODELS: dict[str, RelationModel] = {cls.__name__: cls for cls in _RELATION_CLASSES}

ACTIVE_RELATION_TYPES: frozenset[str] = frozenset(cls.RELATION_TYPE for cls in _RELATION_CLASSES)
"""当前有效的 Cypher 边类型（18 种；文档 20 行 = 2 行 CORRESPONDS_TO + 1 行弃用）。"""

DEPRECATED_RELATION_TYPES: frozenset[str] = frozenset({"HAS_INGREDIENT_ROLE"})
"""已弃用边类型（HAS_INGREDIENT_ROLE 并入 COMPOSED_OF.role，§3.2）。"""
