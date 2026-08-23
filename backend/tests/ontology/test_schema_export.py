"""JSON Schema 导出与本体一致性自检（A8.4）。"""

from tcm_kg.ontology import (
    ACTIVE_RELATION_TYPES,
    ENTITY_MODELS,
    ONTOLOGY_VERSION,
    RELATION_MODELS,
    export_json_schemas,
)


def test_ontology_version_matches_design_doc() -> None:
    """ontology-design.md 当前为 v0.4（semver 0.4.0）；冻结后升 1.0。"""
    assert ONTOLOGY_VERSION == "0.4.0"


def test_export_covers_all_models() -> None:
    schemas = export_json_schemas()
    entity_labels = {label.value for label in ENTITY_MODELS}
    relation_names = set(RELATION_MODELS)
    assert entity_labels | relation_names == set(schemas)
    assert len(schemas) == 12 + 19


def test_herb_schema_properties() -> None:
    schema = export_json_schemas()["Herb"]
    props = schema["properties"]
    expected = {
        "name",
        "aliases",
        "pinyin",
        "latin",
        "nature",
        "flavors",
        "meridians",
        "toxicity",
        "dose_range",
        "pregnancy_level",
        "icd11_code",
        "standard_ref",
        "is_excluded_in_formula",
        "provenance",
    }
    assert expected <= set(props)
    assert set(schema["required"]) == {"name", "provenance"}


def test_enum_values_in_schema() -> None:
    """枚举值必须原样出现在 JSON Schema（供 LLM 结构化抽取注入）。"""
    schema = export_json_schemas()["Herb"]
    assert schema["$defs"]["Nature"]["enum"] == [
        "寒",
        "微寒",
        "凉",
        "平",
        "温",
        "微温",
        "热",
        "大热",
    ]
    assert "有毒" in schema["$defs"]["Toxicity"]["enum"]
    assert schema["properties"]["is_excluded_in_formula"]["default"] is False


def test_formula_safety_level_schema() -> None:
    schema = export_json_schemas()["Formula"]
    assert schema["$defs"]["SafetyLevel"]["enum"] == ["safe", "caution"]


def test_composed_of_schema_edge_props() -> None:
    schema = export_json_schemas()["ComposedOf"]
    props = schema["properties"]
    assert {"start", "end", "provenance", "dose", "unit", "raw_dose", "role"} <= set(props)
    # dose 为 float | None：数值约束位于 anyOf 的 number 分支
    assert props["dose"]["anyOf"][0]["exclusiveMinimum"] == 0


def test_relation_types_are_valid_cypher_identifiers() -> None:
    """边类型即 Cypher 关系类型，必须是合法标识符（全大写下划线）。"""
    for rel_type in ACTIVE_RELATION_TYPES:
        assert rel_type.replace("_", "").isalpha()
        assert rel_type == rel_type.upper()
