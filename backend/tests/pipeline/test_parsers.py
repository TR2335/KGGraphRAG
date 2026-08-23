"""C3 parser 单测：合成小样本 fixture，验证本体模型对齐与隔离机制。"""

import json
from pathlib import Path

import pandas as pd

from tcm_kg.ontology import ENTITY_MODELS, RELATION_MODELS, Flavor, Nature, Toxicity
from tcm_kg.pipeline.parse import run_parser
from tcm_kg.pipeline.parsers.curated import CuratedParser
from tcm_kg.pipeline.parsers.nmm import NmmParser
from tcm_kg.pipeline.parsers.openkg import OpenKGParser
from tcm_kg.pipeline.parsers.symmap import SymMapParser, parse_meridians, parse_properties

# ---------- 性味/归经解析 ----------


def test_parse_properties_basic() -> None:
    flavors, nature, toxicity = parse_properties("辛,微苦,平")
    assert flavors == [Flavor.PUNGENT, Flavor.BITTER]
    assert nature == Nature.NEUTRAL
    assert toxicity is None


def test_parse_properties_with_toxicity() -> None:
    flavors, nature, toxicity = parse_properties("辛,苦,温,有小毒")
    assert flavors == [Flavor.PUNGENT, Flavor.BITTER]
    assert nature == Nature.WARM
    assert toxicity == Toxicity.SLIGHT

    flavors, nature, toxicity = parse_properties("辛,热,有大毒")
    assert flavors == [Flavor.PUNGENT]
    assert nature == Nature.HOT
    assert toxicity == Toxicity.HIGHLY_TOXIC


def test_parse_properties_empty_and_garbage() -> None:
    assert parse_properties(None) == ([], None, None)
    assert parse_properties("") == ([], None, None)
    flavors, nature, toxicity = parse_properties("奇怪表述,甘,温")
    assert flavors == [Flavor.SWEET]
    assert nature == Nature.WARM
    assert toxicity is None


def test_parse_meridians() -> None:
    from tcm_kg.ontology import Meridian

    assert parse_meridians("肺,肝") == [Meridian.LUNG, Meridian.LIVER]
    assert parse_meridians("胃,大肠") == [Meridian.STOMACH, Meridian.LARGE_INTESTINE]
    assert parse_meridians(None) == []


# ---------- SymMap parser ----------


def _write_symmap_fixtures(raw_dir: Path) -> None:
    out = raw_dir / "symmap"
    out.mkdir(parents=True)
    pd.DataFrame(
        [
            {
                "Herb_id": 1,
                "Chinese_name": "矮地茶",
                "Pinyin_name": "Aidicha",
                "Latin_name": "Ardisiae Japonicae Herba",
                "Properties_Chinese": "辛,微苦,平",
                "Meridians_Chinese": "肺,肝",
                "Alias": None,
                "Suppress": 0,
            },
            {
                "Herb_id": 2,
                "Chinese_name": "制川乌",
                "Pinyin_name": "Zhichuanwu",
                "Latin_name": None,
                "Properties_Chinese": "辛,苦,热,有毒",
                "Meridians_Chinese": "心,脾",
                "Alias": None,
                "Suppress": 0,
            },
            {
                "Herb_id": 3,
                "Chinese_name": "已废弃药",
                "Pinyin_name": None,
                "Latin_name": None,
                "Properties_Chinese": None,
                "Meridians_Chinese": None,
                "Alias": None,
                "Suppress": 1,  # 官方废弃 → 跳过
            },
        ]
    ).to_excel(out / SymMapParser.FILE_HERB, index=False)
    pd.DataFrame(
        [
            {
                "TCM_symptom_id": 1,
                "TCM_symptom_name": "嗳气",
                "Symptom_pinYin": "Ai Qi",
                "Type": "Ontological terms",
                "Suppress": 0,
            },
            {
                "TCM_symptom_id": 2,
                "TCM_symptom_name": "嗳气频作",
                "Symptom_pinYin": "Ai Qi Pin Zuo",
                "Type": "Synonymous terms",
                "Suppress": 0,
            },
        ]
    ).to_excel(out / SymMapParser.FILE_TCM_SYMPTOM, index=False)
    pd.DataFrame(
        [{"MM_symptom_id": 1, "MM_symptom_name": "Postoperative Pain", "Suppress": 0}]
    ).to_excel(out / SymMapParser.FILE_MM_SYMPTOM, index=False)
    pd.DataFrame(
        [
            {
                "Syndrome_id": 1,
                "Syndrome_name": "下元虚冷",
                "Syndrome_definition": "肾阳虚证……",
                "Suppress": 0,
            },
            {
                "Syndrome_id": 2,
                "Syndrome_name": "下元虚冷",
                "Syndrome_definition": "重复行",
                "Suppress": 0,
            },
        ]
    ).to_excel(out / SymMapParser.FILE_SYNDROME, index=False)


def test_symmap_parser(tmp_path: Path) -> None:
    _write_symmap_fixtures(tmp_path)
    stats = run_parser(SymMapParser, tmp_path, tmp_path / "parsed")

    # 实体计数：Herb 2（Suppress=1 跳过）+ Source 1 + SymptomTCM 1（同义术语跳过）
    # + SymptomWM 1 + Pattern 1（重名去重）
    assert stats.entities == {"Source": 1, "Herb": 2, "SymptomTCM": 1, "SymptomWM": 1, "Pattern": 1}
    assert stats.quarantined == 0

    lines = (tmp_path / "parsed" / "src-symmap.jsonl").read_text(encoding="utf-8").splitlines()
    envelopes = [json.loads(line) for line in lines]
    herbs = [e for e in envelopes if e.get("label") == "Herb"]
    assert herbs[0]["record"]["name"] == "矮地茶"
    assert herbs[0]["record"]["flavors"] == ["辛", "苦"]
    assert herbs[0]["record"]["nature"] == "平"
    assert herbs[0]["record"]["meridians"] == ["肺", "肝"]
    assert herbs[0]["record"]["provenance"]["source_id"] == "src-symmap"
    # 毒性标记解析（制川乌 有毒）
    assert herbs[1]["record"]["toxicity"] == "有毒"
    assert herbs[1]["record"]["nature"] == "热"
    # 全部 envelope 可回验本体模型（C3 验收：校验率 100%）
    for envelope in envelopes:
        if envelope["kind"] == "entity":
            model = ENTITY_MODELS[envelope["label"]].model_validate(envelope["record"])
            assert model is not None


# ---------- OpenKG parser ----------


def test_openkg_parser(tmp_path: Path) -> None:
    out = tmp_path / "openkg"
    out.mkdir(parents=True)
    pd.DataFrame(
        [
            {
                "ID": 11,
                "方剂名称": "安宫牛黄丸",
                "中药名称规范后": "蜂蜜",
                "核对后的中药剂量": None,
                "核对后的剂量单位": None,
                "地位（君臣佐使）": "使",
            },
            {
                "ID": 12,
                "方剂名称": "安宫牛黄丸",
                "中药名称规范后": "黄连",
                "核对后的中药剂量": 30.0,
                "核对后的剂量单位": "克",
                "地位（君臣佐使）": "臣",
            },
        ]
    ).to_excel(out / OpenKGParser.FILE, index=False)
    stats = run_parser(OpenKGParser, tmp_path, tmp_path / "parsed")

    # 同一方剂两行 → Formula 实体去重为 1，组成边 2 条
    assert stats.entities == {"Source": 1, "Formula": 1}
    assert stats.relations == {"COMPOSED_OF": 2}
    lines = (tmp_path / "parsed" / "src-openkg.jsonl").read_text(encoding="utf-8").splitlines()
    edges = [json.loads(line) for line in lines if json.loads(line)["kind"] == "relation"]
    no_dose = next(e for e in edges if e["record"]["end"]["name"] == "蜂蜜")
    assert no_dose["record"]["dose"] is None
    assert no_dose["record"]["role"] == "使"
    with_dose = next(e for e in edges if e["record"]["end"]["name"] == "黄连")
    assert with_dose["record"]["dose"] == 30.0
    assert with_dose["record"]["unit"] == "g"
    assert with_dose["record"]["role"] == "臣"
    ComposedOf = RELATION_MODELS["ComposedOf"]
    assert ComposedOf.model_validate(with_dose["record"]) is not None


# ---------- nmm parser ----------


def test_nmm_parser(tmp_path: Path) -> None:
    out = tmp_path / "nmm"
    out.mkdir(parents=True)
    pd.DataFrame(
        [
            {
                "chp_index": 1,
                "chinese_name": "人参",
                "latin_name": "Ginseng Radix et Rhizoma",
                "english_name": "Ginseng",
                "source_type": "plant",
            },
            {
                "chp_index": 2,
                "chinese_name": "人参",
                "latin_name": "Ginseng Radix et Rhizoma",
                "english_name": "Ginseng",
                "source_type": "plant",
            },
        ]
    ).to_csv(out / NmmParser.FILE, index=False)
    stats = run_parser(NmmParser, tmp_path, tmp_path / "parsed")
    # 重名去重 → 1
    assert stats.entities == {"Source": 1, "Herb": 1}
    herb = json.loads(
        (tmp_path / "parsed" / "src-nmm.jsonl").read_text(encoding="utf-8").splitlines()[1]
    )
    assert herb["record"]["name"] == "人参"
    assert herb["record"]["latin"] == "Ginseng Radix et Rhizoma"


# ---------- curated parser（真实清单，读项目 data/curated） ----------


def test_curated_parser_real_lists(tmp_path: Path) -> None:
    """真实 curated 清单：十八反 87 对 + 十九畏 7 对（犀角×2 跳过）+ 妊娠 73。"""
    # raw_dir.parent 需指向含 curated/ 的目录：借 data/raw 结构
    raw_dir = tmp_path / "raw"
    curated = tmp_path / "curated"
    raw_dir.mkdir()
    curated.mkdir()
    curated_source = Path(__file__).resolve().parents[3] / "data" / "curated"
    for csv_name in ("shiba_fan.csv", "shijiu_wei.csv", "pregnancy_contra.csv"):
        (curated / csv_name).write_text(
            (curated_source / csv_name).read_text(encoding="utf-8-sig"), encoding="utf-8-sig"
        )

    stats = run_parser(CuratedParser, raw_dir, tmp_path / "parsed")
    # 十八反：乌头组 5×13 + 甘草组 2×5 + 藜芦组 1×12 = 87
    assert stats.relations["CONTRAINDICATED_WITH"] == 87 + 7
    assert stats.relations["PREGNANCY_CONTRA"] == 73
    assert stats.entities == {"Source": 1, "Category": 1}
    assert stats.quarantined == 0

    lines = (tmp_path / "parsed" / "src-curator-v0.jsonl").read_text(encoding="utf-8").splitlines()
    edges = [json.loads(line) for line in lines]
    contra = [e for e in edges if e.get("type") == "CONTRAINDICATED_WITH"]
    shifan = [e for e in contra if e["record"]["type"] == "十八反"]
    shijiu = [e for e in contra if e["record"]["type"] == "十九畏"]
    assert len(shifan) == 87
    assert len(shijiu) == 7
    # 犀角对跳过
    assert all(
        "犀角" not in (e["record"]["start"]["name"], e["record"]["end"]["name"]) for e in shijiu
    )
    # 异名归一：朴硝 → 芒硝
    assert any(e["record"]["end"]["name"] == "芒硝" for e in shijiu)
    # 妊娠边指向固定 Category
    preg = [e for e in edges if e.get("type") == "PREGNANCY_CONTRA"]
    assert all(e["record"]["end"]["name"] == "妊娠禁忌" for e in preg)
    assert all(e["record"]["level"] in ("禁用", "忌用", "慎用") for e in preg)
    # 全部边可回验本体模型
    for e in edges:
        if e["kind"] == "relation":
            model = RELATION_MODELS[
                "ContraindicatedWith" if e["type"] == "CONTRAINDICATED_WITH" else "PregnancyContra"
            ]
            assert model.model_validate(e["record"]) is not None
