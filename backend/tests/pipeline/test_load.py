"""C9 加载器单测：切片构建 + L1/L2 安全逻辑（Neo4j 部分 mock）。"""

import json
from pathlib import Path
from typing import Any

import pytest

from tcm_kg.pipeline.load import apply_safety, build_slice, load_toxic_exclusion


def _entity(label: str, name: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "kind": "entity",
        "label": label,
        "record": {
            "name": name,
            "provenance": {"source_id": "src-test", "confidence": 0.95, "method": "db_import"},
            **(extra or {}),
        },
    }


def _edge(rel_type: str, start: tuple[str, str], end: tuple[str, str]) -> dict[str, Any]:
    return {
        "kind": "relation",
        "type": rel_type,
        "record": {
            "start": {"label": start[0], "name": start[1]},
            "end": {"label": end[0], "name": end[1]},
            "provenance": {"source_id": "src-test", "confidence": 0.95, "method": "db_import"},
        },
    }


def _write_parsed(tmp_path: Path) -> Path:
    parsed = tmp_path / "parsed"
    parsed.mkdir()
    lines = [
        # 基础设施
        _entity("Source", "src-test"),
        _entity("Category", "外感病类术语"),
        # 种子实体
        _entity("Herb", "黄芪", {"nature": "微温", "toxicity": None}),
        _entity("Herb", "甘草"),
        _entity("Herb", "干姜"),
        _entity("Herb", "附子", {"toxicity": "有毒"}),
        _entity("Herb", "半夏", {"toxicity": "有毒"}),  # 有炮制品变体（默认炮制品）
        _entity("Herb", "生半夏", {"toxicity": "有毒"}),  # 严格 L1 名单（生字头）
        _entity("Herb", "麻黄"),
        _entity("Formula", "四逆汤"),
        _entity("Formula", "麻黄汤"),
        _entity("Formula", "含生半夏方"),
        _entity("Pattern", "阳虚证"),
        _entity("SymptomTCM", "恶寒"),
        # 边
        _edge("COMPOSED_OF", ("Formula", "四逆汤"), ("Herb", "附子")),
        _edge("COMPOSED_OF", ("Formula", "四逆汤"), ("Herb", "干姜")),
        _edge("COMPOSED_OF", ("Formula", "四逆汤"), ("Herb", "甘草")),
        _edge("COMPOSED_OF", ("Formula", "麻黄汤"), ("Herb", "麻黄")),
        _edge("COMPOSED_OF", ("Formula", "含生半夏方"), ("Herb", "生半夏")),
        _edge("TREATS_PATTERN", ("Formula", "四逆汤"), ("Pattern", "阳虚证")),
        _edge("HAS_SYMPTOM", ("Pattern", "阳虚证"), ("SymptomTCM", "恶寒")),
    ]
    with (parsed / "src-test.jsonl").open("w", encoding="utf-8") as f:
        for envelope in lines:
            f.write(json.dumps(envelope, ensure_ascii=False) + "\n")
    return parsed


def _write_curated(tmp_path: Path) -> Path:
    curated = tmp_path / "curated"
    curated.mkdir()
    content = (
        "id,name,is_managed,is_raw,processed_variants,toxicity_grade,l1_excluded,basis\n"
        "1,附子,true,true,黑顺片|白附片|炮附片,有毒,true,管理品种\n"
        "2,半夏,true,true,法半夏|姜半夏|清半夏,有毒,true,管理品种\n"
        "3,生半夏,true,true,,有毒,true,管理品种生品\n"
        "4,砒石,true,true,,大毒,true,管理品种（无炮制形态）\n"
        "9,制川乌,false,false,,大毒,false,炮制品\n"
    )
    (curated / "toxic_exclusion.csv").write_text(content, encoding="utf-8-sig")
    return curated


@pytest.fixture
def _fixture_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """将切片种子替换为 fixture 规模（与 _write_parsed 对齐）。"""
    from tcm_kg.pipeline import load as load_mod

    monkeypatch.setattr(
        load_mod, "SEED_HERBS", ["黄芪", "甘草", "干姜", "附子", "半夏", "生半夏", "麻黄"]
    )
    monkeypatch.setattr(load_mod, "SEED_FORMULAS", ["四逆汤", "麻黄汤", "含生半夏方"])
    monkeypatch.setattr(load_mod, "SEED_PATTERNS", ["阳虚证"])
    monkeypatch.setattr(load_mod, "SEED_SYMPTOMS", ["恶寒"])


def test_build_slice_selects_seeds_and_edges(tmp_path: Path, _fixture_seeds: None) -> None:
    """切片构建：种子实体 + 端点可达的边 + 基础设施节点。"""
    parsed = _write_parsed(tmp_path)
    envelopes, counts = build_slice(parsed)

    assert counts["herbs"] == 7
    assert counts["formulas"] == 3
    assert counts["patterns"] == 1
    assert counts["symptoms"] == 1
    # 全部边端点就绪
    names = {e["record"]["name"] for e in envelopes if e["kind"] == "entity"}
    for e in envelopes:
        if e["kind"] == "relation":
            assert e["record"]["start"]["name"] in names
            assert e["record"]["end"]["name"] in names
    # 基础设施含 Source
    assert "src-test" in names


def test_apply_safety_l1_excludes_formula_with_raw_toxic(
    tmp_path: Path, _fixture_seeds: None
) -> None:
    """L1 严格排除：组成含'生'字头生品或无炮制形态品种 → 整方排除。"""
    parsed = _write_parsed(tmp_path)
    curated = _write_curated(tmp_path)
    envelopes, _ = build_slice(parsed)
    safe, stats, exclusion_rows = apply_safety(envelopes, curated)

    # 含生半夏方被整体排除（"生半夏"在严格名单）
    formula_names = [e["record"]["name"] for e in safe if e.get("label") == "Formula"]
    assert "含生半夏方" not in formula_names
    assert stats.l1_excluded_formulas == 1
    assert exclusion_rows[0]["formula"] == "含生半夏方"
    assert "半夏" in exclusion_rows[0]["toxic_herbs"]
    # 其边也排除
    edge_starts = [e["record"]["start"]["name"] for e in safe if e["kind"] == "relation"]
    assert "含生半夏方" not in edge_starts
    # 四逆汤的"附子"为药典默认炮制品 → 不触发 L1（走 L2 caution）
    assert "四逆汤" in formula_names


def test_l1_strict_names_semantics(tmp_path: Path) -> None:
    """严格 L1 名单语义：生字头 + 无炮制形态；有炮制品变体的默认名不在名单。"""
    curated = _write_curated(tmp_path)
    from tcm_kg.pipeline.load import l1_strict_names, load_toxic_exclusion

    toxic = load_toxic_exclusion(curated)
    strict = l1_strict_names(toxic)
    assert "生半夏" in strict  # 生字头
    assert "砒石" in strict  # 无炮制形态
    assert "附子" not in strict  # 有炮制品变体（黑顺片）→ 默认付炮制品
    assert "半夏" not in strict  # 有炮制品变体
    assert "制川乌" not in strict  # 炮制品本身


def test_apply_safety_l2_caution_for_toxic_composition(
    tmp_path: Path, _fixture_seeds: None
) -> None:
    """L2：含'有毒'级成分的方剂 → safety_level=caution；无毒 → safe。"""
    parsed = _write_parsed(tmp_path)
    curated = _write_curated(tmp_path)
    envelopes, _ = build_slice(parsed)
    safe, stats, _ = apply_safety(envelopes, curated)

    safety = {
        e["record"]["name"]: e["record"].get("safety_level")
        for e in safe
        if e.get("label") == "Formula"
    }
    assert safety["四逆汤"] == "caution"  # 含附子（有毒级，炮制品名默认）
    assert safety["麻黄汤"] == "safe"  # 麻黄无毒
    assert stats.l2_caution_formulas == 1


def test_load_toxic_exclusion(tmp_path: Path) -> None:
    curated = _write_curated(tmp_path)
    table = load_toxic_exclusion(curated)
    assert table["附子"]["l1_excluded"] == "true"
    assert table["制川乌"]["l1_excluded"] == "false"
