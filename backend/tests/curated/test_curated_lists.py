"""C2 安全清单结构化校验（C2.1/C2.2/C2.3/C2.5）。

清单为人工结构化初稿（C2.6 用户抽查前），本测试保证：
- 行数/组结构/对数与权威文献一致（官方 28 种逐字核对）；
- 枚举取值与本体（Toxicity/PregnancyLevel）零偏差；
- L1 语义：管理品种 l1_excluded 全 true，炮制品全 false。
"""

import csv
from pathlib import Path

from tcm_kg.ontology import PregnancyLevel, Toxicity

_CURATED = Path(__file__).resolve().parents[3] / "data" / "curated"

# 国务院令第 23 号《医疗用毒性药品管理办法》附录·毒性中药品种（28 种，逐字）
_OFFICIAL_TOXIC_28 = [
    "砒石",
    "砒霜",
    "水银",
    "马钱子",
    "川乌",
    "草乌",
    "白附子",
    "附子",
    "半夏",
    "天南星",
    "巴豆",
    "斑蝥",
    "青娘虫",
    "红娘虫",
    "甘遂",
    "狼毒",
    "藤黄",
    "千金子",
    "天仙子",
    "闹羊花",
    "雪上一枝蒿",
    "红升丹",
    "白降丹",
    "蟾酥",
    "洋金花",
    "红粉",
    "轻粉",
    "雄黄",
]


def _rows(filename: str) -> list[dict[str, str]]:
    with (_CURATED / filename).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_shiba_fan_structure() -> None:
    """十八反：三组齐全、每组 subject/object 齐、无重名。"""
    rows = _rows("shiba_fan.csv")
    groups = {"乌头组", "甘草组", "藜芦组"}
    assert {r["group"] for r in rows} == groups
    for group in groups:
        members = [r for r in rows if r["group"] == group]
        assert any(r["role"] == "subject" for r in members), f"{group} 缺反方"
        assert any(r["role"] == "object" for r in members), f"{group} 缺被反方"
    names = [r["name"] for r in rows]
    assert len(names) == len(set(names))
    # 歌诀句与组一一对应
    verse_by_group = {
        "乌头组": "半蒌贝蔹及攻乌",
        "甘草组": "藻戟遂芫俱战草",
        "藜芦组": "诸参辛芍叛藜芦",
    }
    for r in rows:
        assert r["verse"] == verse_by_group[r["group"]]


def test_shijiu_wei_nine_pairs() -> None:
    """十九畏：恰好 9 对，无重复。"""
    rows = _rows("shijiu_wei.csv")
    assert len(rows) == 9
    pairs = {frozenset((r["herb_a"], r["herb_b"])) for r in rows}
    assert len(pairs) == 9


def test_pregnancy_contra_levels() -> None:
    """妊娠禁忌：级别取值与本体 PregnancyLevel 零偏差，无重名。"""
    rows = _rows("pregnancy_contra.csv")
    valid_levels = {level.value for level in PregnancyLevel} - {"无标记"}
    names = [r["name"] for r in rows]
    assert len(names) == len(set(names))
    for r in rows:
        assert r["level"] in valid_levels, f"{r['name']} 级别非法：{r['level']}"
    assert any(r["level"] == "禁用" for r in rows)
    assert any(r["level"] == "慎用" for r in rows)


def test_toxic_exclusion_official_28() -> None:
    """毒性排除：官方 28 种管理品种逐字齐全，L1 语义正确。"""
    rows = _rows("toxic_exclusion.csv")
    names = [r["name"] for r in rows]
    assert len(names) == len(set(names))
    managed = [r for r in rows if r["is_managed"] == "true"]
    assert {r["name"] for r in managed} == set(_OFFICIAL_TOXIC_28)
    assert len(managed) == 28
    # L1：管理品种全部排除
    assert all(r["l1_excluded"] == "true" for r in managed)
    # 炮制品/普通有毒药：不触发 L1（走 L2 分级）
    for r in rows:
        if r["is_managed"] == "false":
            assert r["l1_excluded"] == "false", r["name"]
            assert r["is_raw"] == "false", r["name"]


def test_toxic_grades_match_ontology() -> None:
    """毒性分级取值与本体 Toxicity 枚举零偏差。"""
    rows = _rows("toxic_exclusion.csv")
    valid_grades = {g.value for g in Toxicity}
    for r in rows:
        assert r["toxicity_grade"] in valid_grades, f"{r['name']} 分级非法"
    # 剂量隐藏矩阵口径：大毒/有毒触发掩码的品种确有登记
    grades = {r["name"]: r["toxicity_grade"] for r in rows}
    for must_be_toxic in ("川乌", "草乌", "马钱子", "斑蝥", "巴豆"):
        assert grades[must_be_toxic] == "大毒"


def test_l1_exclusion_semantics_for_loader() -> None:
    """L1 加载语义预演：管理品种生品名单 = 方剂排除依据。"""
    rows = _rows("toxic_exclusion.csv")
    l1_names = {r["name"] for r in rows if r["l1_excluded"] == "true"}
    # 生半夏触发生品排除，但法半夏等炮制品不在 L1 名单
    assert "半夏" in l1_names
    assert "法半夏" not in l1_names
    # 附子生品在管理品种内；黑顺片等炮制品不触发
    assert "附子" in l1_names
    assert "黑顺片" not in l1_names
