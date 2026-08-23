"""实体模型合法/非法样例单测（A8.4）。"""

import pytest
from pydantic import ValidationError

from tcm_kg.ontology import (
    ENTITY_MODELS,
    Category,
    Component,
    DiseaseTCM,
    DiseaseWM,
    Effect,
    EntityBase,
    Formula,
    Herb,
    Pattern,
    Provenance,
    Source,
    SourceType,
    SymptomTCM,
    SymptomWM,
    TreatmentMethod,
)
from tcm_kg.ontology.enums import (
    DosageForm,
    Flavor,
    FormulaType,
    Meridian,
    Nature,
    PatternCategory,
    PregnancyLevel,
    SafetyLevel,
    Toxicity,
)


def _herb(prov: Provenance) -> Herb:
    return Herb(
        name="黄芪",
        aliases=["北芪"],
        pinyin="huang qi",
        nature=Nature.SLIGHTLY_WARM,
        flavors=[Flavor.SWEET],
        meridians=[Meridian.SPLEEN, Meridian.LUNG],
        toxicity=Toxicity.NONE,
        dose_range="9-30g",
        pregnancy_level=PregnancyLevel.UNMARKED,
        standard_ref="药典2020",
        provenance=prov,
    )


def test_herb_valid(prov: Provenance) -> None:
    herb = _herb(prov)
    assert herb.name == "黄芪"
    assert herb.nature == Nature.SLIGHTLY_WARM
    assert herb.meridians == [Meridian.SPLEEN, Meridian.LUNG]
    assert herb.is_excluded_in_formula is False


def test_herb_excluded_marker(prov: Provenance) -> None:
    """§7.3：排除清单药材（如 生川乌）仍建节点，但带排除标记与毒性。"""
    herb = Herb(
        name="生川乌",
        toxicity=Toxicity.HIGHLY_TOXIC,
        is_excluded_in_formula=True,
        provenance=prov,
    )
    assert herb.is_excluded_in_formula is True
    assert herb.toxicity is not None and herb.toxicity.requires_dose_masking


def test_herb_missing_name(prov: Provenance) -> None:
    with pytest.raises(ValidationError, match="name"):
        Herb(provenance=prov)  # type: ignore[call-arg]


def test_herb_extra_field_forbidden(prov: Provenance) -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        Herb(name="黄芪", unexpected_field=1, provenance=prov)  # type: ignore[call-arg]


def test_herb_bad_nature(prov: Provenance) -> None:
    with pytest.raises(ValidationError):
        Herb(name="黄芪", nature="超寒", provenance=prov)  # type: ignore[arg-type]


def test_formula_valid_and_safety_level_domain(prov: Provenance) -> None:
    formula = Formula(
        name="四逆汤",
        source_dynasty="汉",
        source_book="伤寒论",
        efficacy="回阳救逆",
        formula_type=FormulaType.CLASSIC,
        safety_level=SafetyLevel.CAUTION,  # 含附子（有毒）→ caution（L2 推导结果）
        provenance=prov,
    )
    assert formula.safety_level == SafetyLevel.CAUTION
    with pytest.raises(ValidationError):
        Formula(name="x", safety_level="high_risk", provenance=prov)  # type: ignore[arg-type]


def test_patent_medicine_is_formula_attribute(prov: Provenance) -> None:
    """ADR-011：中成药以 formula_type 属性建模，复用全部关系。"""
    patent = Formula(
        name="藿香正气水",
        formula_type=FormulaType.PATENT,
        dosage_form=DosageForm.ORAL_LIQUID,
        manufacturer="示例药厂",
        provenance=prov,
    )
    assert patent.formula_type == FormulaType.PATENT


def test_disease_tcm_valid(prov: Provenance) -> None:
    disease = DiseaseTCM(name="感冒", code="A01", category_path="A01", provenance=prov)
    assert disease.code == "A01"


def test_pattern_valid(prov: Provenance) -> None:
    pattern = Pattern(
        name="心脾两虚",
        code="B02.07.03",
        category_path=PatternCategory.ZANG_FU,
        provenance=prov,
    )
    assert pattern.category_path == PatternCategory.ZANG_FU


def test_symptom_tcm_valid(prov: Provenance) -> None:
    symptom = SymptomTCM(name="心悸", aliases=["心下悸"], provenance=prov)
    assert symptom.aliases == ["心下悸"]


def test_disease_wm_requires_icd11(prov: Provenance) -> None:
    valid = DiseaseWM(
        name="原发性高血压", icd11_code="BA00", en_name="Essential hypertension", provenance=prov
    )
    assert valid.icd11_code == "BA00"
    with pytest.raises(ValidationError, match="icd11_code"):
        DiseaseWM(name="原发性高血压", provenance=prov)  # type: ignore[call-arg]


def test_symptom_wm_valid(prov: Provenance) -> None:
    symptom = SymptomWM(name="头痛", en_name="Headache", provenance=prov)
    assert symptom.en_name == "Headache"


def test_treatment_method_valid(prov: Provenance) -> None:
    method = TreatmentMethod(name="汗法", code="C01", level="大法", provenance=prov)
    assert method.level == "大法"
    with pytest.raises(ValidationError):
        TreatmentMethod(name="汗法", level="小法", provenance=prov)  # type: ignore[arg-type]


def test_effect_valid(prov: Provenance) -> None:
    effect = Effect(name="补气固表", category="补虚", provenance=prov)
    assert effect.category == "补虚"


def test_component_mw_positive(prov: Provenance) -> None:
    valid = Component(
        name="黄芪甲苷", pubchem_cid=1, molecular_formula="C41H68O14", mw=784.97, provenance=prov
    )
    assert valid.mw == pytest.approx(784.97)
    with pytest.raises(ValidationError):
        Component(name="黄芪甲苷", mw=-1.0, provenance=prov)


def test_source_valid(prov: Provenance) -> None:
    source = Source(
        name="中华人民共和国药典（2020年版一部）",
        type=SourceType.PHARMACOPOEIA,
        citation="引用义务示例",
        license="药典原文仅用于抽取与校验，不分发原文",
        provenance=prov,
    )
    assert source.type == SourceType.PHARMACOPOEIA


def test_category_requires_tree_path(prov: Provenance) -> None:
    valid = Category(name="妊娠禁忌", tree_path="SAFETY.01", level=1, provenance=prov)
    assert valid.tree_path == "SAFETY.01"
    with pytest.raises(ValidationError, match="tree_path"):
        Category(name="妊娠禁忌", provenance=prov)  # type: ignore[call-arg]


def test_registry_complete_and_consistent() -> None:
    """12 类实体全部注册，且 LABEL 与注册键一致（§2）。"""
    assert len(ENTITY_MODELS) == 12
    for label, model in ENTITY_MODELS.items():
        assert model.LABEL is label
        assert issubclass(model, EntityBase)


def test_provenance_confidence_bounds() -> None:
    from tcm_kg.ontology import ProvenanceMethod

    assert Provenance(source_id="s", confidence=1.0, method=ProvenanceMethod.CURATED)
    assert Provenance(source_id="s", confidence=0.0, method=ProvenanceMethod.LLM_EXTRACT)
    with pytest.raises(ValidationError):
        Provenance(source_id="s", confidence=1.5, method=ProvenanceMethod.LLM_EXTRACT)
    with pytest.raises(ValidationError):
        Provenance(source_id="", confidence=0.5, method=ProvenanceMethod.CURATED)


def test_all_entity_types_constructible(prov: Provenance) -> None:
    """合法样例覆盖全部 12 类实体（每类至少一个可构造实例）。"""
    samples = {
        "Herb": _herb(prov),
        "Formula": Formula(name="四逆汤", provenance=prov),
        "DiseaseTCM": DiseaseTCM(name="感冒", provenance=prov),
        "Pattern": Pattern(name="心脾两虚", provenance=prov),
        "SymptomTCM": SymptomTCM(name="心悸", provenance=prov),
        "DiseaseWM": DiseaseWM(name="原发性高血压", icd11_code="BA00", provenance=prov),
        "SymptomWM": SymptomWM(name="头痛", provenance=prov),
        "TreatmentMethod": TreatmentMethod(name="汗法", provenance=prov),
        "Effect": Effect(name="补气固表", provenance=prov),
        "Component": Component(name="黄芪甲苷", provenance=prov),
        "Source": Source(name="药典2020", type=SourceType.PHARMACOPOEIA, provenance=prov),
        "Category": Category(name="妊娠禁忌", tree_path="SAFETY.01", provenance=prov),
    }
    assert set(samples) == {label.value for label in ENTITY_MODELS}
