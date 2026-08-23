"""枚举全集单测（A8.4：全部枚举有测试，值与 ontology-design.md §4 零偏差）。"""

from enum import StrEnum

from tcm_kg.ontology import (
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


def _assert_members(enum_type: type[StrEnum], expected: list[str]) -> None:
    assert [member.value for member in enum_type] == expected


def test_nature() -> None:
    _assert_members(Nature, ["寒", "微寒", "凉", "平", "温", "微温", "热", "大热"])


def test_flavor() -> None:
    _assert_members(Flavor, ["酸", "苦", "甘", "辛", "咸", "涩", "淡"])


def test_meridian() -> None:
    _assert_members(
        Meridian,
        ["肺", "大肠", "胃", "脾", "心", "小肠", "膀胱", "肾", "心包", "三焦", "胆", "肝"],
    )


def test_toxicity() -> None:
    _assert_members(Toxicity, ["无毒", "小毒", "有毒", "大毒"])


def test_safety_level() -> None:
    # high_risk 不存在：被 L1 数据层过滤，不入库（ADR-013）
    _assert_members(SafetyLevel, ["safe", "caution"])


def test_pregnancy_level() -> None:
    _assert_members(PregnancyLevel, ["禁用", "忌用", "慎用", "无标记"])


def test_formula_role() -> None:
    _assert_members(FormulaRole, ["君", "臣", "佐", "使"])


def test_formula_type() -> None:
    _assert_members(FormulaType, ["经方", "时方", "中成药"])


def test_dosage_form() -> None:
    _assert_members(DosageForm, ["丸", "散", "膏", "丹", "颗粒", "口服液", "片", "胶囊"])


def test_dose_unit() -> None:
    _assert_members(DoseUnit, ["g", "mg", "ml"])


def test_synonym_type() -> None:
    _assert_members(SynonymType, ["相须", "相使", "相畏", "相杀"])


def test_contra_type() -> None:
    _assert_members(ContraType, ["十八反", "十九畏"])


def test_pattern_category() -> None:
    _assert_members(
        PatternCategory,
        [
            "八纲证",
            "病因证",
            "气血津液证",
            "脏腑证",
            "经络证",
            "六经证",
            "三焦证",
            "卫气营血证",
        ],
    )


def test_source_type() -> None:
    _assert_members(SourceType, ["典籍", "国家标准", "药典", "数据库", "人工整理"])


def test_provenance_method() -> None:
    _assert_members(ProvenanceMethod, ["curated", "db_import", "llm_extract", "manual_review"])


def test_toxicity_rank_ordering() -> None:
    assert (
        Toxicity.NONE.rank < Toxicity.SLIGHT.rank < Toxicity.TOXIC.rank < Toxicity.HIGHLY_TOXIC.rank
    )


def test_toxicity_dose_masking_matrix() -> None:
    """§7.4 剂量隐藏矩阵：毒性 ∈ {有毒, 大毒} → 掩码；小毒及以下 → 正常展示。"""
    assert Toxicity.TOXIC.requires_dose_masking is True
    assert Toxicity.HIGHLY_TOXIC.requires_dose_masking is True
    assert Toxicity.NONE.requires_dose_masking is False
    assert Toxicity.SLIGHT.requires_dose_masking is False
