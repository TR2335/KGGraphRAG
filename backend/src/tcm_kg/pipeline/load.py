"""C9 入库加载编排：L1 安全过滤 + L2 分级推导 + 100 条垂直切片数据集。

垂直切片（用户决策：先 100 条跑通全流程）：
- 精选种子：30 Herb（含毒性药验安全链路）+ 10 Formula + 10 Pattern + 20 SymptomTCM
  + 关联边 + 禁忌边 + Source/Category 基础设施节点；
- L1 过滤：COMPOSED_OF 终点命中 toxic_exclusion 生品名单（l1_excluded=true）
  → 该方剂整体跳过并记 exclusion_report.csv（ADR-013）；
- L2 推导：方剂含"有毒/大毒"级成分 → safety_level=caution，否则 safe；
  BATMAN 源方剂（组成不完整）一律 caution（C3.3 决策）；
- 幂等：MERGE 语义天然幂等（跑两遍计数不变）。
"""

import csv
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tcm_kg.core.logging import get_logger
from tcm_kg.graphdb.repo import Neo4jRepo
from tcm_kg.ontology import Toxicity

logger = get_logger(__name__)

CURATED_DIR = Path(__file__).resolve().parents[2] / ".." / "data" / "curated"

# ---------- 垂直切片种子（~100 实体 + 关联边） ----------

# 30 味 Herb：常用药 + 毒性药（验证 L1/L2/L3 安全全链路）
SEED_HERBS = [
    "黄芪",
    "人参",
    "当归",
    "白术",
    "茯苓",
    "甘草",
    "金银花",
    "连翘",
    "麻黄",
    "桂枝",
    "杏仁",
    "石膏",
    "知母",
    "黄芩",
    "黄连",
    "生地黄",
    "熟地黄",
    "白芍",
    "川芎",
    "桃仁",
    "红花",
    "大黄",
    "芒硝",
    "枳实",
    # 毒性/安全验证组
    "附子",
    "干姜",
    "炙甘草",  # 四逆汤（附子 → caution）
    "制川乌",  # 大毒炮制品（caution，不入 L1）
    "半夏",  # 生品在 L1 名单（若出现在方剂组成 → 整方跳过）
]

# 10 首经典方剂（组成完整可验证）
SEED_FORMULAS = [
    "四逆汤",
    "麻黄汤",
    "白虎汤",
    "银翘散",
    "四物汤",
    "补中益气汤",
    "归脾汤",
    "六味地黄丸",
    "参苓白术散",
    "逍遥散",
]

SEED_PATTERNS = [
    "气虚证",
    "血虚证",
    "阴虚证",
    "阳虚证",
    "风寒束表证",
    "风热犯表证",
    "心脾两虚",
    "肝肾阴虚",
    "脾胃虚弱",
    "肝郁血虚",
]

SEED_SYMPTOMS = [
    "心悸",
    "失眠",
    "健忘",
    "乏力",
    "气短",
    "自汗",
    "面色苍白",
    "头晕",
    "头痛",
    "发热",
    "恶寒",
    "咳嗽",
    "口渴",
    "尿黄",
    "便秘",
    "腹泻",
    "食少",
    "腹胀",
    "月经不调",
    "痛经",
]


@dataclass
class LoadStats:
    """C9.6 入库统计。"""

    entities: dict[str, int] = field(default_factory=dict)
    relations: dict[str, int] = field(default_factory=dict)
    l1_excluded_formulas: int = 0
    l2_caution_formulas: int = 0
    missing_endpoints: list[str] = field(default_factory=list)


def load_toxic_exclusion(curated_dir: Path) -> dict[str, dict[str, str]]:
    """toxic_exclusion.csv → {药名: 行}（L1/L2 判定依据）。"""
    path = curated_dir / "toxic_exclusion.csv"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        return {row["name"]: row for row in csv.DictReader(f)}


# ---------- envelope 流构建（从 parsed JSONL 精选） ----------


def _iter_parsed(parsed_dir: Path) -> Iterator[dict[str, Any]]:
    for jsonl in sorted(parsed_dir.glob("*.jsonl")):
        if jsonl.name.endswith(".quarantine.jsonl"):
            continue
        with jsonl.open(encoding="utf-8") as fh:
            for line in fh:
                envelope = json.loads(line)
                if envelope.get("kind") in ("entity", "relation"):
                    yield envelope


def build_slice(
    parsed_dir: Path, curated_dir: Path | None = None
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """精选种子实体 + 关联边 → (envelopes, 计数)。

    实体：种子全集 + 被种子边引用的端点（含 Source/Category 基础设施）；
    边：两端都在种子集合内的全部边。
    """
    seed_herbs = set(SEED_HERBS)
    seed_formulas = set(SEED_FORMULAS)
    seed_patterns = set(SEED_PATTERNS)
    seed_symptoms = set(SEED_SYMPTOMS)

    # 第一遍：收集种子实体 + 种子引用的端点
    entities: list[dict[str, Any]] = []
    wanted_edges: list[dict[str, Any]] = []
    known_names: set[str] = set()

    # 基础设施：全部 Source + Category（数量小且必要）
    for envelope in _iter_parsed(parsed_dir):
        if envelope["kind"] == "entity" and envelope["label"] in ("Source", "Category"):
            name = envelope["record"]["name"]
            if name not in known_names:
                known_names.add(name)
                entities.append(envelope)
        elif envelope["kind"] == "entity":
            label = envelope["label"]
            name = envelope["record"]["name"]
            wanted = (
                (label == "Herb" and name in seed_herbs)
                or (label == "Formula" and name in seed_formulas)
                or (label == "Pattern" and name in seed_patterns)
                or (label == "SymptomTCM" and name in seed_symptoms)
            )
            if wanted and name not in known_names:
                known_names.add(name)
                entities.append(envelope)
                # 别名也标记为已知（别名入图谱的 name 空间）
        elif envelope["kind"] == "relation":
            start, end = envelope["record"]["start"], envelope["record"]["end"]
            wanted = (
                (start["label"] == "Herb" and start["name"] in seed_herbs)
                or (start["label"] == "Formula" and start["name"] in seed_formulas)
                or (end["label"] == "Herb" and end["name"] in seed_herbs)
                or (end["label"] == "Pattern" and end["name"] in seed_patterns)
                or (end["label"] == "SymptomTCM" and end["name"] in seed_symptoms)
            )
            if wanted:
                wanted_edges.append(envelope)
                for ref in (start, end):
                    if ref["name"] not in known_names:
                        known_names.add(ref["name"])

    # 第二遍：补齐边端点实体（如 COMPOSED_OF 的非种子 Herb）
    edge_endpoint_names = set()
    for edge in wanted_edges:
        edge_endpoint_names.add(edge["record"]["start"]["name"])
        edge_endpoint_names.add(edge["record"]["end"]["name"])
    missing = edge_endpoint_names - known_names
    if missing:
        for envelope in _iter_parsed(parsed_dir):
            if (
                envelope["kind"] == "entity"
                and envelope["record"]["name"] in missing
                and envelope["record"]["name"] not in known_names
            ):
                known_names.add(envelope["record"]["name"])
                entities.append(envelope)

    # 过滤边：两端实体均存在
    valid_edges = [
        e
        for e in wanted_edges
        if e["record"]["start"]["name"] in known_names and e["record"]["end"]["name"] in known_names
    ]

    counts = {
        "entities": len(entities),
        "relations": len(valid_edges),
        "herbs": sum(1 for e in entities if e["label"] == "Herb"),
        "formulas": sum(1 for e in entities if e["label"] == "Formula"),
        "patterns": sum(1 for e in entities if e["label"] == "Pattern"),
        "symptoms": sum(1 for e in entities if e["label"] == "SymptomTCM"),
    }
    return entities + valid_edges, counts


# ---------- L1 / L2 ----------


def l1_strict_names(toxic: dict[str, dict[str, str]]) -> set[str]:
    """严格 L1 名单：方剂组成中出现即整方排除。

    药典调剂规则（国务院令第 23 号第九条）："对处方未注明'生用'的毒性中药，
    应当付炮制品"——故方剂组成写规范名（附子/川乌/半夏）默认为炮制品，
    不触发 L1（走 L2 分级）。
    严格排除两类：
    1. 明确"生"字头的生品名（生川乌/生半夏/生附子…）；
    2. 无炮制品变体的管理品种（砒石/水银/斑蝥/蟾酥/雄黄…——不存在"制砒石"）。
    """
    strict: set[str] = set()
    for name, row in toxic.items():
        if row.get("l1_excluded") != "true":
            continue
        if name.startswith("生") or not (row.get("processed_variants") or "").strip():
            strict.add(name)
    return strict


def apply_safety(
    envelopes: list[dict[str, Any]], curated_dir: Path | None = None
) -> tuple[list[dict[str, Any]], LoadStats, list[dict[str, str]]]:
    """L1 过滤 + L2 分级推导（ADR-013 三层防线的数据层）。

    L1（严格）：组成含生品名（生XX）或无炮制形态管理品种 → 整方排除；
    L2：组成含有毒/大毒级成分（含默认炮制品名的管理品种）→ caution。
    返回 (安全 envelopes, 统计, 排除报告行)。
    """
    curated = curated_dir or CURATED_DIR.resolve()
    toxic = load_toxic_exclusion(curated)
    stats = LoadStats()

    strict_l1 = l1_strict_names(toxic)
    # 毒性等级表（含炮制品条目）
    toxicity_by_herb = {name: row["toxicity_grade"] for name, row in toxic.items()}

    # 毒性信息从 parsed Herb 实体补全（SymMap 性味解析结果）
    herb_toxicity: dict[str, str] = {}
    for envelope in envelopes:
        if envelope["kind"] == "entity" and envelope.get("label") == "Herb":
            tox = envelope["record"].get("toxicity")
            if tox:
                herb_toxicity[envelope["record"]["name"]] = tox
    # curated 表优先（药典口径）
    herb_toxicity.update({k: v for k, v in toxicity_by_herb.items() if v})

    # L1：含严格生品/无炮制形态品种的方剂整体排除
    formula_composition: dict[str, list[str]] = {}
    for envelope in envelopes:
        if envelope["kind"] == "relation" and envelope.get("type") == "COMPOSED_OF":
            formula = envelope["record"]["start"]["name"]
            herb = envelope["record"]["end"]["name"]
            formula_composition.setdefault(formula, []).append(herb)

    excluded_formulas: set[str] = set()
    exclusion_rows: list[dict[str, str]] = []
    for formula, herbs in formula_composition.items():
        hits = sorted(set(herbs) & strict_l1)
        if hits:
            excluded_formulas.add(formula)
            stats.l1_excluded_formulas += 1
            exclusion_rows.append(
                {
                    "formula": formula,
                    "toxic_herbs": "|".join(hits),
                    "reason": "L1:含毒性管理品种生品/无炮制形态品种（国务院令第23号）",
                }
            )

    # L2：剩余方剂按成分毒性分级
    result: list[dict[str, Any]] = []
    for envelope in envelopes:
        if envelope["kind"] == "entity" and envelope.get("label") == "Formula":
            name = envelope["record"]["name"]
            if name in excluded_formulas:
                continue  # L1 整体跳过（实体 + 边）
            herbs = formula_composition.get(name, [])
            has_toxic = any(
                herb_toxicity.get(h) in (Toxicity.TOXIC.value, Toxicity.HIGHLY_TOXIC.value)
                for h in herbs
            )
            # BATMAN 源组成不完整（C3.3 决策）→ 一律 caution
            is_batman = envelope["record"]["provenance"]["source_id"] == "src-batman"
            safety = "caution" if (has_toxic or is_batman) else "safe"
            if safety == "caution":
                stats.l2_caution_formulas += 1
            record = dict(envelope["record"])
            record["safety_level"] = safety
            result.append({**envelope, "record": record})
        elif envelope["kind"] == "relation":
            if envelope["record"]["start"]["name"] in excluded_formulas:
                continue
            result.append(envelope)
        else:
            result.append(envelope)
    return result, stats, exclusion_rows


# ---------- 编排 ----------


def load_100(parsed_dir: Path, repo: Neo4jRepo, exclusion_report: Path) -> dict[str, Any]:
    """垂直切片全流程：精选 → 安全过滤 → 入库 → 统计。"""
    envelopes, slice_counts = build_slice(parsed_dir)
    safe_envelopes, stats, exclusion_rows = apply_safety(envelopes)

    # 入库
    load_stats = repo.load_envelopes(safe_envelopes)
    stats.entities = repo.counts_by_label()
    stats.relations = repo.counts_by_rel()

    # 排除报告（可审计，ADR-013）
    exclusion_report.parent.mkdir(parents=True, exist_ok=True)
    with exclusion_report.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["formula", "toxic_herbs", "reason"])
        writer.writeheader()
        writer.writerows(exclusion_rows)

    return {
        "slice": slice_counts,
        "l1_excluded": stats.l1_excluded_formulas,
        "l2_caution": stats.l2_caution_formulas,
        "graph_labels": stats.entities,
        "graph_rels": stats.relations,
        "loaded": load_stats,
    }
