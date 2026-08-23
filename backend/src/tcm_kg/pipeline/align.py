"""实体对齐（C6 召回 → C7 精判 → C8 审核队列）。

流程（MASTER_PLAN）：
- C6.1 候选池：parsed JSONL 全部实体（同 label 分池），canonical name + aliases 入池，
  记录 (label, name, source_id, is_alias_of)；
- C6.2 召回：候选池文本 bge-m3 嵌入（内存索引）→ 每个实体 top-K 相似候选
  （余弦；只保留跨源或跨条目对，自比对排除）；
- C6.3 召回评估：人工标注 50 对算召回率（labeled_pairs.csv，可选）；
- C7 精判：LLM（可选注入）判 same/related/different + 理由；
  无 LLM 时规则降级（字符等价/包含/编辑距离/相似度阈值组合）；
- C8 审核队列：低置信与 related 对 → review_queue.csv（人工裁决回流）；
  same 高置信对 → merge_candidates.jsonl（C9 加载器按规范名 MERGE 消费）。

输出（data/aligned/）：
- decisions.jsonl：全部判定对（a, b, label, verdict, confidence, reason, method, sim）
- review_queue.csv：待人工（C8.1 清单：实体对+相似度+建议+理由）
- merge_candidates.jsonl：自动合并候选（verdict=same 且 confidence >= auto_merge_threshold）
"""

import csv
import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import numpy as np

from tcm_kg.core.logging import get_logger
from tcm_kg.pipeline.embedding import Embedder

logger = get_logger(__name__)

# 相似度阈值（bge-m3 实测标定：别名≈0.58，无关≈0.25）
SIM_HARD_SAME = 0.90  # 规则精判：几乎同形（含归一化等价）
SIM_AUTO_MERGE = 0.75  # same 判定的自动合并线（规则模式下）
SIM_CANDIDATE = 0.45  # 召回候选线：低于此不进精判
SIM_LIKELY_DIFFERENT = 0.35  # 明显不同（规则模式直接 different）


class Verdict(StrEnum):
    """精判结论。"""

    SAME = "same"
    RELATED = "related"
    DIFFERENT = "different"


@dataclass(frozen=True)
class PoolEntry:
    """候选池条目：一个可对齐名称（canonical 或 alias）。"""

    label: str
    text: str  # canonical name 或 alias 文本
    canonical: str  # 归属的规范名
    source_id: str
    is_alias: bool


@dataclass
class CandidatePair:
    """召回出的一对候选（待精判）。"""

    a: PoolEntry
    b: PoolEntry
    sim: float


@dataclass
class Decision:
    """精判结论（decisions.jsonl 一行）。"""

    label: str
    a: str  # 规范名 A
    b: str  # 规范名 B
    a_source: str
    b_source: str
    sim: float
    verdict: str
    confidence: float
    reason: str
    method: str  # rule | llm | human


# ---------- C6.1 候选池 ----------


def build_pool(parsed_dir: Path) -> dict[str, list[PoolEntry]]:
    """parsed/*.jsonl → {label: [PoolEntry]}（canonical + alias 全入池）。"""
    pool: dict[str, list[PoolEntry]] = {}
    for jsonl in sorted(parsed_dir.glob("*.jsonl")):
        if jsonl.name.endswith(".quarantine.jsonl"):
            continue
        with jsonl.open(encoding="utf-8") as fh:
            for line in fh:
                envelope = json.loads(line)
                if envelope.get("kind") != "entity":
                    continue
                record = envelope["record"]
                label = envelope["label"]
                source_id = record["provenance"]["source_id"]
                canonical = record.get("name", "")
                if not canonical:
                    continue
                pool.setdefault(label, []).append(
                    PoolEntry(
                        label=label,
                        text=canonical,
                        canonical=canonical,
                        source_id=source_id,
                        is_alias=False,
                    )
                )
                for alias in record.get("aliases", []) or []:
                    if alias and alias != canonical:
                        pool[label].append(
                            PoolEntry(
                                label=label,
                                text=alias,
                                canonical=canonical,
                                source_id=source_id,
                                is_alias=True,
                            )
                        )
    # 池内去重（同源同文本只留一条；跨源保留——正是要判定的对象）
    for label in pool:
        seen: set[tuple[str, str]] = set()
        deduped: list[PoolEntry] = []
        for entry in pool[label]:
            key = (entry.source_id, entry.text)
            if key not in seen:
                seen.add(key)
                deduped.append(entry)
        pool[label] = deduped
    return pool


# ---------- C6.2 召回 ----------


def recall_topk(
    entries: list[PoolEntry],
    embedder: Embedder,
    topk: int = 10,
    batch_size: int = 64,
) -> list[list[tuple[int, float]]]:
    """池内全量召回：每个条目 → [(候选下标, sim), ...]（降序，排除自身）。

    返回与 entries 等长的列表；候选含跨源同文本（sim=1.0）与近邻。
    """
    texts = [e.text for e in entries]
    matrix = _encode_batches(embedder, texts, batch_size)
    # 分块点积（3 万×3 万 float32 ≈ 3.6GB，必须分块）
    result: list[list[tuple[int, float]]] = []
    for start in range(0, len(texts), 1024):
        block = matrix[start : start + 1024] @ matrix.T  # (block, n)
        rows, cols = np.where(block >= SIM_CANDIDATE)
        for row_in_block, col in zip(rows.tolist(), cols.tolist(), strict=True):
            i = start + row_in_block
            if i == col:
                continue
            if (
                entries[i].source_id == entries[col].source_id
                and entries[i].text == entries[col].text
            ):
                continue  # 同源同文本（池构建已去重，防御）
            result_len = len(result)
            while result_len <= i:
                result.append([])
                result_len += 1
            result[i].append((col, float(block[row_in_block][col])))
    top_lists: list[list[tuple[int, float]]] = [[] for _ in texts]
    for i, cands in enumerate(result):
        cands.sort(key=lambda t: -t[1])
        top_lists[i] = cands[:topk]
    return top_lists


def _encode_batches(embedder: Embedder, texts: list[str], batch_size: int) -> np.ndarray:
    parts = [embedder.encode(texts[i : i + batch_size]) for i in range(0, len(texts), batch_size)]
    if not parts:
        return np.zeros((0, embedder.dim), dtype=np.float32)
    return np.vstack(parts)


def candidate_pairs(
    entries: list[PoolEntry],
    top_lists: list[list[tuple[int, float]]],
) -> list[CandidatePair]:
    """召回结果 → 去重候选对（i<j 规范化；同 canonical 自身对排除）。"""
    seen: set[tuple[int, int]] = set()
    pairs: list[CandidatePair] = []
    for i, cands in enumerate(top_lists):
        for j, sim in cands:
            key = (min(i, j), max(i, j))
            if key in seen:
                continue
            seen.add(key)
            a, b = entries[key[0]], entries[key[1]]
            if a.canonical == b.canonical and a.source_id == b.source_id:
                continue  # 同一实体的 alias 对 canonical（内部关系，非对齐对象）
            pairs.append(CandidatePair(a=a, b=b, sim=sim))
    return pairs


# ---------- C7 精判 ----------


def _char_normalized(text: str) -> str:
    """中文常用形近归一（全半角括号/空白/标点删除）。轻量规则，不引重依赖。"""
    table = str.maketrans("（）［］【】", "()[][]")
    return (
        text.translate(table)
        .replace(" ", "")
        .replace("　", "")
        .replace("，", "")
        .replace("。", "")
        .replace("；", "")
        .replace("：", "")
    )


def _edit_ratio(a: str, b: str) -> float:
    """相似度 = 1 - levenshtein/max_len（短字符串专用）。"""
    if a == b:
        return 1.0
    la, lb = len(a), len(b)
    if la == 0 or lb == 0:
        return 0.0
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        for j in range(1, lb + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
        prev = cur
    return 1 - prev[lb] / max(la, lb)


# 炮制/部位词：仅相差这些词的药名是不同实体（安全语义：生品≠炮制品，
# 巴豆/巴豆霜、天南星/制天南星、马钱子/马钱子粉 均为 toxic_exclusion L1 分界）
_PROCESS_PREFIXES = (
    "制",
    "炒",
    "炙",
    "煅",
    "酒",
    "盐",
    "醋",
    "姜",
    "蜜",
    "生",
    "熟",
    "焦",
    "血",
    "鲜",
)
_PROCESS_SUFFIXES = ("霜", "焦", "炭", "粉", "叶", "花", "皮", "仁", "子", "母", "胶", "须", "头")


def _processing_variant_diff(a: str, b: str) -> bool:
    """两药名是否仅相差炮制前缀/后缀或部位后缀。

    如 巴豆/巴豆霜、珍珠/珍珠母、何首乌/制何首乌、马钱子/马钱子粉。
    """
    if len(a) == len(b):
        return False
    shorter, longer = (a, b) if len(a) < len(b) else (b, a)
    if longer.startswith(shorter):
        return longer[len(shorter) :] in _PROCESS_SUFFIXES
    if longer.endswith(shorter):
        return longer[: len(longer) - len(shorter)] in _PROCESS_PREFIXES
    return False


def rule_judge(pair: CandidatePair) -> Decision:
    """规则精判（无 LLM 降级路径）——安全优先：自动合并宁缺毋滥。

    实测校准（bge-m3 + Herb 池抽查）：短中文名语义空间中"近名不同药"
    高度常见（赤芍/白芍、茯苓/猪苓、党参/明党参 sim≈0.8+），纯语义阈值
    判 same 会产生危险误合并（巴豆/巴豆霜 是 L1 生熟分界）。
    判定顺序：
    1. 归一化等价 → same 0.98（跨源同名，主要合并通道）；
    2. 炮制/部位词差异 → related（明确不自动合并）；
    3. 长名近似包含（min≥3 字，长度差≤1）→ same 0.95；
    4. 编辑距离 ≥ 0.85 且 sim ≥ 0.5 → same 0.90（4 字以上 1 字差）；
    5. 其余一律 related/different 进人工审核（C8 队列）。
    """
    a, b = _char_normalized(pair.a.text), _char_normalized(pair.b.text)
    if a == b:
        return _decide(pair, Verdict.SAME, 0.98, "字符等价（归一化后）", "rule")
    if _processing_variant_diff(a, b):
        return _decide(pair, Verdict.RELATED, 0.90, "炮制/部位词差异（不同实体，安全语义）", "rule")
    if (a in b or b in a) and min(len(a), len(b)) >= 3 and abs(len(a) - len(b)) <= 1:
        return _decide(pair, Verdict.SAME, 0.95, "长名近似包含", "rule")
    char_sim = _edit_ratio(a, b)
    if char_sim >= 0.85 and pair.sim >= 0.5:
        return _decide(
            pair, Verdict.SAME, 0.90, f"编辑距离 {char_sim:.2f} + 语义 {pair.sim:.2f}", "rule"
        )
    if pair.sim >= 0.55:
        return _decide(pair, Verdict.RELATED, 0.60, f"语义近似 {pair.sim:.2f}，需复核", "rule")
    return _decide(pair, Verdict.DIFFERENT, 0.80, f"语义差距 {pair.sim:.2f}", "rule")


def _decide(
    pair: CandidatePair, verdict: Verdict, confidence: float, reason: str, method: str
) -> Decision:
    return Decision(
        label=pair.a.label,
        a=pair.a.canonical,
        b=pair.b.canonical,
        a_source=pair.a.source_id,
        b_source=pair.b.source_id,
        sim=round(pair.sim, 4),
        verdict=verdict.value,
        confidence=confidence,
        reason=reason,
        method=method,
    )


class LLMJudge:
    """LLM 精判（C7.1）：注入 StructuredLLM；判 same/related/different + 理由。"""

    def __init__(self, llm: Any):
        from pydantic import BaseModel, Field

        self._llm = llm

        class JudgeOutput(BaseModel):
            verdict: str = Field(description="same | related | different")
            confidence: float = Field(ge=0, le=1)
            reason: str = Field(description="一句话理由（中文）")

        self._output_cls = JudgeOutput

    async def judge(self, pair: CandidatePair) -> Decision:
        system = (
            "你是中医药实体对齐专家。判断两个名称是否指同一实体。"
            "输出 verdict∈{same,related,different}：same=同一实体（别名/异体字/全半角差异）；"
            "related=同大类但不同实体；different=无关。"
        )
        user = (
            f"实体类型：{pair.a.label}\n"
            f"名称A：{pair.a.text}（源：{pair.a.source_id}）\n"
            f"名称B：{pair.b.text}（源：{pair.b.source_id}）\n"
            f"语义相似度：{pair.sim:.2f}"
        )
        result = await self._llm.extract(self._output_cls, system, user)
        data = result.data
        verdict = (
            data.verdict if data.verdict in {v.value for v in Verdict} else Verdict.RELATED.value
        )
        return _decide(pair, Verdict(verdict), data.confidence, data.reason, "llm")


# ---------- 编排：对齐主流程 ----------


def align_label_pool(
    entries: list[PoolEntry],
    embedder: Embedder,
    topk: int = 10,
    judge: Any = None,
    auto_merge_threshold: float = 0.85,
) -> tuple[list[Decision], list[Decision], list[Decision]]:
    """单池对齐：召回 + 精判 → (全部判定, 待审核, 自动合并候选)。"""
    top_lists = recall_topk(entries, embedder, topk=topk)
    pairs = candidate_pairs(entries, top_lists)
    decisions: list[Decision] = []
    for pair in pairs:
        if judge is not None:
            import asyncio

            decisions.append(asyncio.run(judge.judge(pair)))
        else:
            decisions.append(rule_judge(pair))
    review = [
        d
        for d in decisions
        if d.verdict == Verdict.RELATED.value or d.confidence < auto_merge_threshold
    ]
    merge = [
        d
        for d in decisions
        if d.verdict == Verdict.SAME.value and d.confidence >= auto_merge_threshold
    ]
    return decisions, review, merge


def write_outputs(
    out_dir: Path,
    decisions: list[Decision],
    review: list[Decision],
    merge: list[Decision],
) -> None:
    """C7.2/C8.1 落盘：decisions.jsonl / review_queue.csv / merge_candidates.jsonl。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "decisions.jsonl").open("w", encoding="utf-8") as fh:
        for d in decisions:
            fh.write(json.dumps(d.__dict__, ensure_ascii=False) + "\n")
    with (out_dir / "merge_candidates.jsonl").open("w", encoding="utf-8") as fh:
        for d in merge:
            fh.write(json.dumps(d.__dict__, ensure_ascii=False) + "\n")
    with (out_dir / "review_queue.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            ["label", "a", "a_source", "b", "b_source", "sim", "verdict", "confidence", "reason"]
        )
        for d in review:
            writer.writerow(
                [
                    d.label,
                    d.a,
                    d.a_source,
                    d.b,
                    d.b_source,
                    d.sim,
                    d.verdict,
                    d.confidence,
                    d.reason,
                ]
            )


def evaluate_recall(
    decisions: list[Decision], labeled_pairs: list[tuple[str, str, str]]
) -> dict[str, float]:
    """C6.3 召回评估：标注集 (a, b, 'same') 中被判定为 same 的比例。"""
    if not labeled_pairs:
        return {}
    predicted_same = {frozenset((d.a, d.b)) for d in decisions if d.verdict == Verdict.SAME.value}
    hit = sum(1 for a, b, _ in labeled_pairs if frozenset((a, b)) in predicted_same)
    return {"labeled": len(labeled_pairs), "recalled_same": hit, "recall": hit / len(labeled_pairs)}
