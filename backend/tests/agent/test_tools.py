"""E1.7 消毒器 + E1 工具单测：剂量隐藏矩阵 / 警示文案 / 白名单（FakeRepo）。"""

from typing import Any

import pytest

from tcm_kg.agent.sanitizer import (
    MASK,
    requires_mask,
    sanitize_cypher_rows,
    sanitize_formula,
    sanitize_herb,
)
from tcm_kg.agent.tools import AgentTools

# ---------- 消毒器：§7.4 剂量隐藏矩阵 ----------


def test_requires_mask_matrix() -> None:
    """矩阵判定：caution 方剂 / 有毒大毒药材 → True；其余 False。"""
    assert requires_mask("Formula", {"safety_level": "caution"})
    assert not requires_mask("Formula", {"safety_level": "safe"})
    assert not requires_mask("Formula", {})
    assert requires_mask("Herb", {"toxicity": "有毒"})
    assert requires_mask("Herb", {"toxicity": "大毒"})
    assert not requires_mask("Herb", {"toxicity": "小毒"})
    assert not requires_mask("Herb", {"toxicity": "无毒"})
    assert requires_mask("Herb", {"is_excluded_in_formula": True})
    assert not requires_mask("Herb", {})
    assert not requires_mask("Effect", {})


def test_sanitize_herb_masks_dose() -> None:
    """有毒药材：dose_range 掩码 + 标准警示。"""
    record = {"name": "附子", "toxicity": "有毒", "dose_range": "3-15g"}
    sanitized = sanitize_herb(record)
    assert sanitized["dose_range"] == MASK
    assert "执业中医师" in sanitized["_safety_warning"]
    assert "不提供剂量" in sanitized["_safety_warning"]
    # 原记录不被修改（纯函数）
    assert record["dose_range"] == "3-15g"


def test_sanitize_herb_safe_passthrough() -> None:
    """无毒药材：正常展示。"""
    record = {"name": "黄芪", "toxicity": "无毒", "dose_range": "9-30g"}
    assert sanitize_herb(record) == record


def test_sanitize_formula_caution() -> None:
    """caution 方剂：usage 掩码 + 毒性组成剂量掩码 + 命中毒药材列表。"""
    record = {
        "name": "四逆汤",
        "usage": "水煎服，附子先煎",
        "safety_level": "caution",
    }
    components = [
        {"herb": "附子", "dose": 9.0, "unit": "g", "raw_dose": "三两", "toxicity": "有毒"},
        {"herb": "干姜", "dose": 6.0, "unit": "g", "raw_dose": "一两五钱", "toxicity": None},
    ]
    sanitized = sanitize_formula(record, components)
    assert sanitized["usage"] == MASK
    warning = sanitized["_safety_warning"]
    assert "附子" in warning  # 命中毒药材列表
    assert "方剂" in warning
    comps = {c["herb"]: c for c in sanitized["_components"]}
    assert comps["附子"]["dose"] is None
    assert comps["附子"]["raw_dose"] == MASK
    assert comps["干姜"]["dose"] == 6.0  # 无毒组成正常


def test_sanitize_formula_safe() -> None:
    """safe 方剂：组成与用法正常展示。"""
    record = {"name": "四君子汤", "usage": "水煎服", "safety_level": "safe"}
    components = [{"herb": "人参", "dose": 9.0, "toxicity": "无毒"}]
    sanitized = sanitize_formula(record, components)
    assert sanitized["usage"] == "水煎服"
    assert "_safety_warning" not in sanitized


def test_sanitize_cypher_rows_bypass_guard() -> None:
    """text2cypher 旁路防护：毒性行剂量字段兜底掩码。"""
    rows = [
        {"name": "附子", "toxicity": "有毒", "dose_range": "3-15g"},
        {"name": "黄芪", "toxicity": "无毒", "dose_range": "9-30g"},
        {"f": "某方", "safety_level": "caution", "usage": "原用法"},
    ]
    sanitized = sanitize_cypher_rows(rows)
    assert sanitized[0]["dose_range"] == MASK
    assert sanitized[1]["dose_range"] == "9-30g"  # 无毒行不掩
    assert sanitized[2]["usage"] == MASK


# ---------- 工具层 ----------


class FakeRepo:
    """内存假图谱（脚本化查询结果队列）。"""

    def __init__(self) -> None:
        self.queries: list[str] = []
        self._queue: list[list[dict[str, Any]]] = []

    def enqueue(self, rows: list[dict[str, Any]]) -> None:
        self._queue.append(rows)

    def run(self, query: str, **_params: Any) -> list[dict[str, Any]]:
        self.queries.append(query)
        if self._queue:
            return self._queue.pop(0)
        return []


def test_tool_get_herb_sanitized() -> None:
    repo = FakeRepo()
    repo.enqueue(
        [
            {
                "name": "附子",
                "toxicity": "有毒",
                "dose_range": "3-15g",
                "effects": ["回阳救逆"],
            }
        ]
    )
    tools = AgentTools(repo)
    result = tools.get_herb("附子")
    assert result is not None
    assert result["dose_range"] == MASK
    assert result["_safety_warning"]


def test_tool_get_formula_sanitized() -> None:
    repo = FakeRepo()
    repo.enqueue(
        [
            {
                "name": "四逆汤",
                "usage": "水煎服",
                "safety_level": "caution",
                "components": [
                    {"herb": "附子", "dose": 9.0, "raw_dose": "三两", "toxicity": "有毒"}
                ],
                "patterns": ["少阴病证"],
                "diseases": [],
            }
        ]
    )
    tools = AgentTools(repo)
    result = tools.get_formula("四逆汤")
    assert result is not None
    assert result["usage"] == MASK
    assert result["_components"][0]["dose"] is None
    assert "附子" in result["_safety_warning"]


def test_tool_match_patterns_scoring() -> None:
    """辨证工具：评分结果透传（主症必配+次症加权在 Cypher 内实现）。"""
    repo = FakeRepo()
    repo.enqueue(
        [
            {
                "pattern": "心脾两虚",
                "score": 4,
                "primary_hits": ["心悸"],
                "secondary_hits": ["失眠", "乏力"],
            }
        ]
    )
    tools = AgentTools(repo)
    results = tools.match_patterns(["心悸", "失眠", "乏力"])
    assert results[0]["pattern"] == "心脾两虚"
    assert results[0]["primary_hits"] == ["心悸"]
    assert set(results[0]["secondary_hits"]) == {"失眠", "乏力"}


def test_tool_check_contraindications() -> None:
    repo = FakeRepo()
    repo.enqueue([{"a": "甘草", "b": "甘遂", "contra_type": "十八反", "verse": "藻戟遂芫俱战草"}])
    repo.enqueue([{"a": "巴豆", "level": "禁用"}])
    repo.enqueue([{"a": "附子", "toxicity": "有毒"}])
    tools = AgentTools(repo)
    result = tools.check_contraindications(["甘草", "甘遂", "巴豆", "附子"])
    assert result["has_conflicts"] is True
    assert result["conflicts"][0]["type"] == "十八反"
    assert result["conflicts"][0]["herb_a"] == "甘草"
    assert result["conflicts"][0]["verse"] == "藻戟遂芫俱战草"
    assert result["pregnancy_warnings"][0]["level"] == "禁用"
    assert result["toxicity_warnings"][0]["herb"] == "附子"


def test_tool_run_cypher_whitelist() -> None:
    """只读白名单：写操作拒绝。"""
    repo = FakeRepo()
    tools = AgentTools(repo)
    with pytest.raises(ValueError, match="仅允许只读"):
        tools.run_cypher("MATCH (n) DETACH DELETE n")
    with pytest.raises(ValueError, match="仅允许只读"):
        tools.run_cypher("MERGE (n:Herb {name:'x'})")
    repo.enqueue([{"name": "黄芪"}])
    assert tools.run_cypher("MATCH (h:Herb) RETURN h.name AS name LIMIT 5") == [{"name": "黄芪"}]
