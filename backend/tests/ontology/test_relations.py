"""关系模型合法/非法样例单测（A8.4）：定义域/值域校验与边属性。"""

from typing import Any, cast

import pytest
from pydantic import ValidationError

from tcm_kg.ontology import (
    ACTIVE_RELATION_TYPES,
    DEPRECATED_RELATION_TYPES,
    RELATION_MODELS,
    AliasedIn,
    AllaysSymptom,
    BelongsTo,
    ComposedOf,
    ContainedIn,
    ContraindicatedWith,
    CorrespondsToDisease,
    CorrespondsToSymptom,
    EntityType,
    FromSource,
    HasEffect,
    HasSymptom,
    IndicatesMethod,
    Manifests,
    NodeRef,
    PregnancyContra,
    ProcessedFrom,
    Provenance,
    Restrains,
    SynergisticWith,
    TreatsDisease,
    TreatsPattern,
)
from tcm_kg.ontology.enums import (
    ContraType,
    DoseUnit,
    FormulaRole,
    PregnancyLevel,
    SynonymType,
)


def _ref(label: EntityType, name: str) -> NodeRef:
    return NodeRef(label=label, name=name)


def HERB(name: str) -> NodeRef:
    return _ref(EntityType.HERB, name)


def FORMULA(name: str) -> NodeRef:
    return _ref(EntityType.FORMULA, name)


def test_composed_of_valid(prov: Provenance) -> None:
    edge = ComposedOf(
        start=FORMULA("四逆汤"),
        end=HERB("附子"),
        dose=9.0,
        unit=DoseUnit.GRAM,
        raw_dose="三两",
        role=FormulaRole.MONARCH,
        provenance=prov,
    )
    assert edge.start.name == "四逆汤"
    assert edge.role == FormulaRole.MONARCH


def test_composed_of_domain_violation(prov: Provenance) -> None:
    with pytest.raises(ValidationError, match="定义域违规"):
        ComposedOf(start=HERB("黄芪"), end=HERB("附子"), provenance=prov)


def test_composed_of_negative_dose(prov: Provenance) -> None:
    with pytest.raises(ValidationError):
        ComposedOf(start=FORMULA("四逆汤"), end=HERB("附子"), dose=-3.0, provenance=prov)


def test_has_effect_valid(prov: Provenance) -> None:
    edge = HasEffect(
        start=HERB("黄芪"),
        end=_ref(EntityType.EFFECT, "补气固表"),
        source_text="补气固表，利尿托毒",
        provenance=prov,
    )
    assert edge.source_text is not None


def test_treats_pattern_valid(prov: Provenance) -> None:
    edge = TreatsPattern(
        start=FORMULA("归脾汤"),
        end=_ref(EntityType.PATTERN, "心脾两虚"),
        provenance=prov,
    )
    assert edge.end.name == "心脾两虚"


def test_treats_pattern_herb_start_allowed(prov: Provenance) -> None:
    assert TreatsPattern(
        start=HERB("黄芪"), end=_ref(EntityType.PATTERN, "气虚证"), provenance=prov
    )


def test_treats_disease_valid(prov: Provenance) -> None:
    assert TreatsDisease(
        start=FORMULA("银翘散"), end=_ref(EntityType.DISEASE_TCM, "风温"), provenance=prov
    )


def test_indicates_method_valid(prov: Provenance) -> None:
    assert IndicatesMethod(
        start=FORMULA("麻黄汤"), end=_ref(EntityType.TREATMENT_METHOD, "汗法"), provenance=prov
    )


def test_indicates_method_domain_violation(prov: Provenance) -> None:
    with pytest.raises(ValidationError, match="定义域违规"):
        IndicatesMethod(
            start=HERB("麻黄"), end=_ref(EntityType.TREATMENT_METHOD, "汗法"), provenance=prov
        )


def test_has_symptom_is_primary(prov: Provenance) -> None:
    edge = HasSymptom(
        start=_ref(EntityType.PATTERN, "心脾两虚"),
        end=_ref(EntityType.SYMPTOM_TCM, "心悸"),
        is_primary=True,
        provenance=prov,
    )
    assert edge.is_primary is True
    default_edge = HasSymptom(
        start=_ref(EntityType.PATTERN, "心脾两虚"),
        end=_ref(EntityType.SYMPTOM_TCM, "健忘"),
        provenance=prov,
    )
    assert default_edge.is_primary is False


def test_has_symptom_range_violation(prov: Provenance) -> None:
    with pytest.raises(ValidationError, match="值域违规"):
        HasSymptom(
            start=_ref(EntityType.PATTERN, "心脾两虚"),
            end=_ref(EntityType.SYMPTOM_WM, "心悸"),
            provenance=prov,
        )


def test_allays_symptom_valid(prov: Provenance) -> None:
    assert AllaysSymptom(
        start=HERB("酸枣仁"), end=_ref(EntityType.SYMPTOM_TCM, "失眠"), provenance=prov
    )


def test_corresponds_to_disease_valid(prov: Provenance) -> None:
    edge = CorrespondsToDisease(
        start=_ref(EntityType.DISEASE_TCM, "眩晕"),
        end=_ref(EntityType.DISEASE_WM, "原发性高血压"),
        mapping_source="SymMap",
        provenance=prov,
    )
    assert edge.mapping_source == "SymMap"


def test_corresponds_to_disease_wrong_pair(prov: Provenance) -> None:
    with pytest.raises(ValidationError):
        CorrespondsToDisease(
            start=_ref(EntityType.SYMPTOM_TCM, "心悸"),
            end=_ref(EntityType.DISEASE_WM, "原发性高血压"),
            provenance=prov,
        )


def test_corresponds_to_symptom_valid(prov: Provenance) -> None:
    assert CorrespondsToSymptom(
        start=_ref(EntityType.SYMPTOM_TCM, "头痛"),
        end=_ref(EntityType.SYMPTOM_WM, "头痛"),
        mapping_source="SymMap",
        provenance=prov,
    )


def test_contraindicated_with_valid(prov: Provenance) -> None:
    """十八反：甘草 反 甘遂（藻戟遂芫俱战草）。"""
    edge = ContraindicatedWith(
        start=HERB("甘草"),
        end=HERB("甘遂"),
        type=ContraType.EIGHTEEN_ANTAGONISMS,
        verse="藻戟遂芫俱战草",
        provenance=prov,
    )
    assert edge.type == ContraType.EIGHTEEN_ANTAGONISMS


def test_contraindicated_with_range_violation(prov: Provenance) -> None:
    with pytest.raises(ValidationError, match="值域违规"):
        ContraindicatedWith(
            start=HERB("甘草"),
            end=FORMULA("四逆汤"),
            type=ContraType.EIGHTEEN_ANTAGONISMS,
            provenance=prov,
        )


def test_pregnancy_contra_valid(prov: Provenance) -> None:
    edge = PregnancyContra(
        start=HERB("巴豆"),
        end=_ref(EntityType.CATEGORY, "妊娠禁忌"),
        level=PregnancyLevel.PROHIBITED,
        provenance=prov,
    )
    assert edge.RELATION_TYPE == "PREGNANCY_CONTRA"


def test_pregnancy_contra_wrong_category(prov: Provenance) -> None:
    with pytest.raises(ValidationError, match="妊娠禁忌"):
        PregnancyContra(
            start=HERB("巴豆"),
            end=_ref(EntityType.CATEGORY, "补虚药"),
            level=PregnancyLevel.PROHIBITED,
            provenance=prov,
        )


def test_synergistic_with_valid(prov: Provenance) -> None:
    assert SynergisticWith(
        start=HERB("石膏"), end=HERB("知母"), type=SynonymType.MUTUAL_REINFORCEMENT, provenance=prov
    )


def test_synergistic_with_rejects_restraint_type(prov: Provenance) -> None:
    """增效关系只允许 相须/相使（cast 绕过静态检查以触发运行时校验）。"""
    with pytest.raises(ValidationError):
        SynergisticWith(
            start=HERB("石膏"),
            end=HERB("知母"),
            type=cast("Any", SynonymType.MUTUAL_RESTRAINT),
            provenance=prov,
        )


def test_restrains_valid(prov: Provenance) -> None:
    assert Restrains(
        start=HERB("生姜"), end=HERB("半夏"), type=SynonymType.MUTUAL_DETOXICATION, provenance=prov
    )


def test_processed_from_valid(prov: Provenance) -> None:
    edge = ProcessedFrom(start=HERB("熟地黄"), end=HERB("地黄"), method="九蒸九晒", provenance=prov)
    assert edge.method == "九蒸九晒"


def test_belongs_to_valid(prov: Provenance) -> None:
    assert BelongsTo(start=HERB("黄芪"), end=_ref(EntityType.CATEGORY, "补虚药"), provenance=prov)


def test_belongs_to_domain_violation(prov: Provenance) -> None:
    with pytest.raises(ValidationError, match="定义域违规"):
        BelongsTo(
            start=_ref(EntityType.SOURCE, "药典2020"),
            end=_ref(EntityType.CATEGORY, "补虚药"),
            provenance=prov,
        )


def test_from_source_valid_and_category_excluded(prov: Provenance) -> None:
    assert FromSource(start=HERB("黄芪"), end=_ref(EntityType.SOURCE, "药典2020"), provenance=prov)
    with pytest.raises(ValidationError, match="定义域违规"):
        FromSource(
            start=_ref(EntityType.CATEGORY, "补虚药"),
            end=_ref(EntityType.SOURCE, "药典2020"),
            provenance=prov,
        )


def test_from_source_source_never_starts(prov: Provenance) -> None:
    """§3.2：Source 只作为值域——Source → Source 的 FROM_SOURCE 边违规。"""
    with pytest.raises(ValidationError, match="定义域违规"):
        FromSource(
            start=_ref(EntityType.SOURCE, "药典2020"),
            end=_ref(EntityType.SOURCE, "中医药学名词"),
            provenance=prov,
        )


def test_contained_in_valid(prov: Provenance) -> None:
    assert ContainedIn(
        start=_ref(EntityType.COMPONENT, "黄芪甲苷"),
        end=HERB("黄芪"),
        content_reference="药典2020 一部",
        provenance=prov,
    )


def test_manifests_valid(prov: Provenance) -> None:
    assert Manifests(
        start=_ref(EntityType.DISEASE_WM, "原发性高血压"),
        end=_ref(EntityType.SYMPTOM_WM, "头痛"),
        provenance=prov,
    )


def test_aliased_in_valid(prov: Provenance) -> None:
    assert AliasedIn(
        start=HERB("黄芪"), end=_ref(EntityType.SOURCE, "中医药学名词"), provenance=prov
    )


def test_registry_counts_match_design_doc() -> None:
    """文档 §3 共 20 行：19 个有效关系类（CORRESPONDS_TO 两行共享边类型）+ 1 个弃用。"""
    assert len(RELATION_MODELS) == 19
    assert len(ACTIVE_RELATION_TYPES) == 18
    assert "CORRESPONDS_TO" in ACTIVE_RELATION_TYPES
    assert frozenset({"HAS_INGREDIENT_ROLE"}) == DEPRECATED_RELATION_TYPES
    assert not (ACTIVE_RELATION_TYPES & DEPRECATED_RELATION_TYPES)
