"""C6/C7/C8 对齐单测：FakeEmbedder（确定性向量）+ 规则精判全链路（零网络零模型）。"""

import json
from pathlib import Path

import numpy as np

from tcm_kg.pipeline.align import (
    CandidatePair,
    PoolEntry,
    Verdict,
    align_label_pool,
    build_pool,
    candidate_pairs,
    evaluate_recall,
    recall_topk,
    rule_judge,
    write_outputs,
)


class FakeEmbedder:
    """确定性嵌入：同组文本向量几乎相同（相似度≈0.97），非同组低相似。"""

    dim = 8

    def __init__(self, groups: dict[str, list[str]] | None = None):
        self.groups = groups or {}

    def _base_vec(self, key: str) -> np.ndarray:
        seed = sum(ord(c) for c in key)
        vec = np.array(
            [((seed * (i + 1)) % 97) / 97 - 0.5 for i in range(self.dim)], dtype=np.float32
        )
        return vec / (np.linalg.norm(vec) or 1.0)

    def encode(self, texts: list[str]) -> np.ndarray:
        out = []
        for text in texts:
            group_key = next((g for g, members in self.groups.items() if text in members), None)
            if group_key is not None:
                # 同组：组向量 + 文本小扰动（相似度约 0.97）
                vec = 0.95 * self._base_vec(group_key) + 0.05 * self._base_vec(text)
                vec = vec / (np.linalg.norm(vec) or 1.0)
            else:
                vec = self._base_vec(text)
            out.append(vec)
        return np.vstack(out) if out else np.zeros((0, self.dim), dtype=np.float32)


def _entry(text: str, source: str, canonical: str | None = None, label: str = "Herb") -> PoolEntry:
    return PoolEntry(
        label=label, text=text, canonical=canonical or text, source_id=source, is_alias=False
    )


def _write_parsed(tmp_path: Path) -> Path:
    parsed = tmp_path / "parsed"
    parsed.mkdir()
    # 两个源：symmap 与 nmm 各有黄芪（同名跨源，应对齐 same）
    (parsed / "src-symmap.jsonl").write_text(
        json.dumps(
            {
                "kind": "entity",
                "label": "Herb",
                "record": {
                    "name": "黄芪",
                    "aliases": ["黄耆"],
                    "provenance": {"source_id": "src-symmap"},
                },
            },
            ensure_ascii=False,
        )
        + "\n"
        + json.dumps(
            {
                "kind": "entity",
                "label": "Herb",
                "record": {
                    "name": "当归",
                    "aliases": [],
                    "provenance": {"source_id": "src-symmap"},
                },
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    (parsed / "src-nmm.jsonl").write_text(
        json.dumps(
            {
                "kind": "entity",
                "label": "Herb",
                "record": {"name": "黄耆", "aliases": [], "provenance": {"source_id": "src-nmm"}},
            },
            ensure_ascii=False,
        )
        + "\n"
        + json.dumps(
            {
                "kind": "entity",
                "label": "Formula",
                "record": {"name": "四逆汤", "aliases": [], "provenance": {"source_id": "src-nmm"}},
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return parsed


def test_build_pool(tmp_path: Path) -> None:
    """C6.1：池构建（canonical + alias，同源去重，跨源保留）。"""
    parsed = _write_parsed(tmp_path)
    pool = build_pool(parsed)
    herbs = pool["Herb"]
    texts = [(e.text, e.source_id) for e in herbs]
    assert ("黄芪", "src-symmap") in texts
    assert ("黄耆", "src-symmap") in texts  # alias 入池
    assert ("黄耆", "src-nmm") in texts  # 跨源保留
    assert ("当归", "src-symmap") in texts
    assert len([t for t in texts if t == ("黄芪", "src-symmap")]) == 1  # 同源去重
    assert pool["Formula"][0].text == "四逆汤"


def test_rule_judge_same_variants() -> None:
    """规则精判：等价/长名包含 → same；短编辑距离差 → review（安全收紧）。"""
    # 字符等价（全半角/标点差异）
    pair = CandidatePair(a=_entry("黄芪汤", "s1"), b=_entry("黄芪汤。", "s2"), sim=0.99)
    assert rule_judge(pair).verdict == Verdict.SAME.value
    # 长名近似包含（3 字以上，差 1 字）
    pair = CandidatePair(a=_entry("四逆汤", "s1"), b=_entry("四逆汤 ", "s2"), sim=0.99)
    assert rule_judge(pair).verdict == Verdict.SAME.value
    pair = CandidatePair(a=_entry("参苓白术散", "s1"), b=_entry("苓白术散参", "s2"), sim=0.8)
    # 编辑距离 0.8（5 字 1 差）→ 收紧后不再自动合并，进 review
    pair = CandidatePair(a=_entry("参苓白术散", "s1"), b=_entry("参苓白术汤", "s2"), sim=0.8)
    decision = rule_judge(pair)
    assert decision.verdict == Verdict.RELATED.value


def test_rule_judge_related_and_different() -> None:
    """规则精判：中档 related，低档 different。"""
    pair = CandidatePair(a=_entry("黄芪", "s1"), b=_entry("当归", "s2"), sim=0.6)
    assert rule_judge(pair).verdict == Verdict.RELATED.value
    pair = CandidatePair(a=_entry("黄芪", "s1"), b=_entry("犀角地黄汤", "s2"), sim=0.3)
    assert rule_judge(pair).verdict == Verdict.DIFFERENT.value


def test_rule_judge_safety_no_false_merge() -> None:
    """安全回归（实测校准）：近名不同药不得自动合并。

    这些用例全部来自 Herb 池实测的误合并抽查——纯语义阈值会判 same。
    """
    dangerous_pairs = [
        ("赤芍", "白芍", 0.86),  # 不同药
        ("茯苓", "猪苓", 0.81),  # 不同药
        ("大蓟", "小蓟", 0.86),  # 不同药
        ("党参", "明党参", 0.81),  # 不同药
        ("红豆蔻", "豆蔻", 0.86),  # 不同药
        ("老鹳草", "蓍草", 0.86),  # 不同药
    ]
    for a, b, sim in dangerous_pairs:
        pair = CandidatePair(a=_entry(a, "s1"), b=_entry(b, "s2"), sim=sim)
        decision = rule_judge(pair)
        assert decision.verdict != "same", f"{a}/{b} 不得自动合并（实测误合并回归）"


def test_rule_judge_processing_suffix_boundary() -> None:
    """炮制/部位词差异 → related（L1 生熟分界，含前缀炮制品）。"""
    cases = [
        ("巴豆", "巴豆霜"),  # 后缀炮制品（toxic_exclusion L1 分界）
        ("珍珠", "珍珠母"),  # 部位
        ("龟甲", "龟甲胶"),  # 胶类
        ("草乌", "草乌叶"),  # 部位
        ("何首乌", "制何首乌"),  # 前缀炮制品
        ("马钱子", "马钱子粉"),  # 粉后缀（toxic_exclusion L1 分界）
        ("天南星", "制天南星"),  # 前缀炮制品（toxic_exclusion L1 分界）
        ("瓜蒌子", "炒瓜蒌子"),  # 前缀炮制品
    ]
    for a, b in cases:
        pair = CandidatePair(a=_entry(a, "s1"), b=_entry(b, "s2"), sim=0.85)
        decision = rule_judge(pair)
        assert decision.verdict == "related", f"{a}/{b} 应判 related（安全语义）"
        assert "炮制/部位" in decision.reason


def test_recall_and_pairs() -> None:
    """C6.2：召回 + 候选对去重 + 自身排除。"""
    groups = {"huangqi": ["黄芪", "黄耆"]}
    embedder = FakeEmbedder(groups)
    entries = [
        _entry("黄芪", "src-a"),
        _entry("黄耆", "src-b"),
        _entry("当归", "src-a"),
        _entry("犀角", "src-c"),
    ]
    top_lists = recall_topk(entries, embedder, topk=5)
    pairs = candidate_pairs(entries, top_lists)
    pair_texts = {frozenset((p.a.text, p.b.text)) for p in pairs}
    assert frozenset(("黄芪", "黄耆")) in pair_texts  # 同组召回
    assert all(frozenset(("当归", "黄芪")) not in pair_texts for _ in [1])  # 非同组通常低于阈值


def test_align_label_pool_end_to_end() -> None:
    """全链路：池 → 召回 → 规则精判 → 三分类输出。

    - 跨源同名（黄芪/黄芪）→ 字符等价 → 自动合并；
    - 近似异体（黄芪/黄耆）→ 规则收紧后进 review（安全优先）。
    """
    embedder = FakeEmbedder()  # 同文本 → 同向量（sim=1.0）
    entries = [
        _entry("黄芪", "src-symmap"),
        _entry("黄芪", "src-nmm"),
        _entry("当归", "src-symmap"),
    ]
    decisions, review, merge = align_label_pool(entries, embedder, topk=5)
    assert decisions, "应产生判定"
    same_pairs = [d for d in decisions if d.verdict == Verdict.SAME.value]
    assert any(d.a == "黄芪" and d.b == "黄芪" for d in same_pairs)
    # 高置信 same 进 merge；低置信/related 进 review
    assert all(d.confidence >= 0.85 for d in merge)
    assert all(d.verdict != "same" or d.confidence < 0.85 for d in review)

    # 近似异体（黄耆）不自动合并 → review
    entries2 = [
        _entry("黄芪", "src-symmap"),
        _entry("黄耆", "src-nmm"),
    ]
    embedder2 = FakeEmbedder({"near": ["黄芪", "黄耆"]})
    _, review2, merge2 = align_label_pool(entries2, embedder2, topk=5)
    assert not any(d.a == "黄耆" or d.b == "黄耆" for d in merge2)


def test_write_outputs(tmp_path: Path) -> None:
    """C7.2/C8.1：三个输出文件落盘。"""
    pair = CandidatePair(a=_entry("黄芪", "src-symmap"), b=_entry("黄芪", "src-nmm"), sim=1.0)
    decision = rule_judge(pair)
    assert decision.verdict == "same"
    write_outputs(tmp_path, [decision], [], [decision])
    assert (tmp_path / "decisions.jsonl").exists()
    assert (tmp_path / "merge_candidates.jsonl").exists()
    assert (tmp_path / "review_queue.csv").exists()
    row = json.loads((tmp_path / "decisions.jsonl").read_text(encoding="utf-8"))
    assert row["a"] == "黄芪" and row["b"] == "黄芪"
    assert row["method"] == "rule"


def test_evaluate_recall() -> None:
    """C6.3：召回评估（标注 same 对的命中率）。"""
    d1 = CandidatePair(a=_entry("黄芪", "s1"), b=_entry("黄芪。", "s2"), sim=0.9)  # 等价 → same
    d2 = CandidatePair(a=_entry("当归", "s1"), b=_entry("当归须", "s2"), sim=0.7)  # 缀差 → related
    decisions = [rule_judge(d1), rule_judge(d2)]
    labeled = [("黄芪", "黄芪。", "same"), ("甘草", "生甘草", "same")]
    metrics = evaluate_recall(decisions, labeled)
    assert metrics["labeled"] == 2
    assert metrics["recalled_same"] == 1
    assert metrics["recall"] == 0.5
    assert evaluate_recall(decisions, []) == {}
