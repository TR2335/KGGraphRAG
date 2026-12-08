# ===================================================================
# 文件：tools.py
# 用途：Agent 临床工具集（混合检索+精排/药材/方剂/辨证/配伍禁忌/中西药相互作用/原文检索/处方核验）
# 所属层级：agent 层（E1 · Agent 与知识存储交互的唯一受控接口，兼容 Neo4j 与 SQLiteGraphStore）
# ===================================================================

"""E1 Agent 临床工具集：混合检索+精排 + 辨证 + 十八反/中西药相互作用 + 五重处方安全核验。"""

from __future__ import annotations

import csv
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from tcm_kg.agent.sanitizer import (
    WARNING_TEMPLATE,
    sanitize_cypher_rows,
    sanitize_formula,
    sanitize_herb,
)
from tcm_kg.api.contracts import Evidence, SafetyDecision
from tcm_kg.core.logging import get_logger
from tcm_kg.ontology import TreatsPattern
from tcm_kg.pipeline.embedding import Embedder
from tcm_kg.pipeline.load import CURATED_DIR, l1_strict_names, load_toxic_exclusion
from tcm_kg.retrieval.hybrid import HybridRetriever, rows_to_evidence
from tcm_kg.retrieval.reranker import HybridReranker, Reranker

logger = get_logger(__name__)

_READONLY_ALLOWED = ("MATCH", "RETURN", "WITH", "UNWIND", "OPTIONAL")
_FORBIDDEN_KEYWORDS = (
    "CREATE",
    "MERGE",
    "DELETE",
    "DETACH",
    "SET ",
    "REMOVE",
    "DROP",
    "LOAD CSV",
    "CALL",
    "FOREACH",
)

COLLOQUIAL_SYMPTOM_MAP: dict[str, str] = {
    "睡不着": "失眠",
    "入睡困难": "失眠",
    "失眠多梦": "失眠",
    "多梦": "失眠",
    "多梦易醒": "失眠",
    "心慌": "心悸",
    "心跳快": "心悸",
    "没力气": "乏力",
    "疲劳": "乏力",
    "疲乏": "乏力",
    "倦怠": "乏力",
    "神疲乏力": "乏力",
    "没胃口": "食少",
    "食欲不振": "食少",
    "纳差": "食少",
    "吃不下": "食少",
    "怕冷": "恶寒",
    "畏寒": "恶寒",
    "发烧": "发热",
    "头昏": "头晕",
    "眩晕": "头晕",
    "拉肚子": "腹泻",
    "便溏": "腹泻",
    "大便干": "便秘",
    "大便干结": "便秘",
    "气促": "气短",
    "喘气费力": "气短",
    "面色萎黄": "面色苍白",
    "脸色苍白": "面色苍白",
    "肚子胀": "腹胀",
    "小便黄": "尿黄",
}


def normalize_symptoms(raw_symptoms: list[str]) -> list[str]:
    """将患者口语化症状扩展/归一化为规范中医症状术语（去重保序）。"""
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_symptoms:
        term = raw.strip()
        if not term:
            continue
        mapped = COLLOQUIAL_SYMPTOM_MAP.get(term)
        if mapped is None:
            for colloquial, canonical in COLLOQUIAL_SYMPTOM_MAP.items():
                if colloquial in term and canonical not in seen:
                    seen.add(canonical)
                    out.append(canonical)
        elif mapped not in seen:
            seen.add(mapped)
            out.append(mapped)
        if term not in seen:
            seen.add(term)
            out.append(term)
    return out


@lru_cache(maxsize=4)
def load_curated_drug_interactions(curated_dir: str) -> tuple[dict[str, Any], ...]:
    """读取人工精校中西药相互作用表（含中文名/英文名/别名）。"""
    path = Path(curated_dir) / "herb_drug_interactions.csv"
    if not path.exists():
        return ()
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            aliases = [
                a.strip().lower() for a in (row.get("drug_aliases") or "").split("|") if a.strip()
            ]
            rows.append(
                {
                    "herb": row["herb"].strip(),
                    "drug_wm": row["drug_wm"].strip(),
                    "drug_en": (row.get("drug_en") or "").strip(),
                    "drug_tokens": frozenset(
                        tok
                        for tok in (
                            row["drug_wm"].strip().lower(),
                            (row.get("drug_en") or "").strip().lower(),
                            *aliases,
                        )
                        if tok
                    ),
                    "severity": row["severity"].strip(),
                    "mechanism": row["mechanism"].strip(),
                    "clinical_action": row["clinical_action"].strip(),
                    "evidence_grade": (row.get("evidence_grade") or "").strip() or None,
                }
            )
    return tuple(rows)


@lru_cache(maxsize=4)
def load_curated_passages(curated_dir: str) -> tuple[dict[str, Any], ...]:
    """读取权威原文片段（classic_passages.jsonl），用于原文级 Hybrid GraphRAG 溯源。"""
    path = Path(curated_dir) / "classic_passages.jsonl"
    if not path.exists():
        return ()
    items = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8-sig").splitlines()
        if line.strip()
    ]
    return tuple(items)


def known_western_drug_terms(curated_dir: Path | None = None) -> tuple[str, ...]:
    """返回已知西药规范名/别名/英文名集合，供规则路由与前端提示使用。"""
    cdir = str((curated_dir or CURATED_DIR).resolve())
    terms: list[str] = []
    seen: set[str] = set()
    for row in load_curated_drug_interactions(cdir):
        for cand in (row["drug_wm"], row["drug_en"]):
            if cand and cand not in seen:
                seen.add(cand)
                terms.append(cand)
    return tuple(terms)


class GraphRepo(Protocol):
    """工具层依赖的最小仓储协议（Neo4jRepo / SQLiteGraphStore / FakeRepo 均实现）。"""

    def run(self, query: str, **params: Any) -> list[dict[str, Any]]: ...


class AgentTools:
    """临床领域工具集（HybridRetriever+精排 + 图谱查询 + 中西药核验 + 五重安全消毒）。"""

    def __init__(
        self,
        repo: GraphRepo,
        *,
        allow_raw_cypher: bool = True,
        embedder: Embedder | None = None,
        reranker: Reranker | None = None,
        curated_dir: Path | None = None,
    ):
        self._repo = repo
        self._allow_raw_cypher = allow_raw_cypher
        self._embedder = embedder
        self._curated_dir = curated_dir or CURATED_DIR.resolve()
        self._reranker = reranker if reranker is not None else HybridReranker()
        self._retriever = HybridRetriever(
            lexical=self._lexical_recall,
            vector=self._vector_recall,
            graph=self._graph_recall,
            passages=self._passage_recall,
            reranker=self._reranker,
        )

    @property
    def allow_raw_cypher(self) -> bool:
        return self._allow_raw_cypher

    def ready(self) -> bool:
        ping = getattr(self._repo, "ping", None)
        return bool(ping()) if callable(ping) else True

    def dataset_version(self) -> str | None:
        fn = getattr(self._repo, "active_dataset_version", None)
        return fn() if callable(fn) else None

    def graph_snapshot(self, limit: int = 120) -> dict[str, list[dict[str, Any]]]:
        safe_limit = max(1, min(int(limit), 2000))
        direct = getattr(self._repo, "graph_snapshot_rows", None)
        if callable(direct):
            return dict(direct(safe_limit))
        nodes = self._repo.run(
            "MATCH (n) WHERE NOT n:DatasetRelease "
            "RETURN labels(n)[0] AS label, n.name AS name, "
            "n.toxicity AS toxicity, n.safety_level AS safety_level LIMIT $limit",
            limit=safe_limit,
        )
        edges = self._repo.run(
            "MATCH (a)-[r]->(b) RETURN a.name AS source, type(r) AS relation, "
            "b.name AS target LIMIT $limit",
            limit=safe_limit * 2,
        )
        names = {n.get("name") for n in nodes}
        return {
            "nodes": nodes,
            "edges": [e for e in edges if e.get("source") in names and e.get("target") in names],
        }

    def entity_neighbors(self, label: str, name: str, limit: int = 50) -> list[dict[str, Any]]:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,40}", label):
            raise ValueError("非法实体标签")
        safe_limit = max(1, min(int(limit), 200))
        direct = getattr(self._repo, "entity_neighbors_rows", None)
        if callable(direct):
            return list(direct(label, name, safe_limit))
        return self._repo.run(
            f"MATCH (n:{label} {{name: $name}})-[r]-(m) "
            "RETURN labels(m)[0] AS label, m.name AS name, type(r) AS relation, "
            "m.prov_source_id AS source_id "
            "LIMIT $limit",
            name=name,
            limit=safe_limit,
        )

    def entity_names(
        self,
        labels: tuple[str, ...] = (
            "Herb",
            "Formula",
            "Pattern",
            "DiseaseTCM",
            "SymptomTCM",
            "TreatmentMethod",
            "DrugWM",
        ),
    ) -> list[dict[str, Any]]:
        direct = getattr(self._repo, "entity_names_rows", None)
        if callable(direct):
            return list(direct(labels))
        return self._repo.run(
            "MATCH (n) WHERE any(l IN $labels WHERE l IN labels(n)) "
            "UNWIND [l IN $labels WHERE l IN labels(n)] AS lb "
            "RETURN n.name AS name, lb AS label",
            labels=list(labels),
        )

    def graph_stats(self) -> dict[str, Any]:
        labels = getattr(self._repo, "counts_by_label", None)
        relations = getattr(self._repo, "counts_by_rel", None)
        return {
            "labels": labels() if callable(labels) else {},
            "relations": relations() if callable(relations) else {},
            "dataset_version": self.dataset_version(),
        }

    # ---------- 混合检索四路召回 + 精排 ----------

    def _lexical_recall(self, query: str, limit: int) -> list[Evidence]:
        fulltext = getattr(self._repo, "fulltext_search", None)
        if callable(fulltext):
            try:
                rows = fulltext(query, limit=limit)
                if rows:
                    return rows_to_evidence(rows)
            except Exception as exc:  # noqa: BLE001
                logger.debug("fulltext_fallback_substring", error=str(exc)[:120])
        return rows_to_evidence(self.search_entities(query, limit=limit))

    def _vector_recall(self, query: str, limit: int) -> list[Evidence]:
        vec_fn = getattr(self._repo, "vector_search", None)
        if self._embedder is None or not callable(vec_fn):
            return []
        try:
            vec = self._embedder.encode([query])[0].tolist()
            rows = vec_fn([float(x) for x in vec], limit=limit)
            return rows_to_evidence(rows)
        except Exception as exc:  # noqa: BLE001
            logger.debug("vector_recall_skipped", error=str(exc)[:120])
            return []

    def _graph_recall(self, query: str, limit: int) -> list[Evidence]:
        if not callable(getattr(self._repo, "fulltext_search", None)):
            return []
        seeds = self._lexical_recall(query, min(3, limit))
        neighbor_rows: list[dict[str, Any]] = []
        for seed in seeds[:2]:
            if not seed.entity_label or not seed.entity_name:
                continue
            try:
                rows = self.entity_neighbors(seed.entity_label, seed.entity_name, limit=5)
                for row in rows:
                    rel_text = f"{seed.entity_name} -[{row.get('relation')}]-> {row.get('name')}"
                    neighbor_rows.append({**row, "text": rel_text})
            except Exception:  # noqa: BLE001
                continue
        return rows_to_evidence(neighbor_rows[:limit])

    def _passage_recall(self, query: str, limit: int) -> list[Evidence]:
        if not callable(getattr(self._repo, "fulltext_search", None)):
            return []
        return self.search_passages(query, limit=min(limit, 5))

    # ---------- 工具 1：实体与混合检索 + 原文检索 ----------

    def search_entities(self, name: str, limit: int = 10) -> list[dict[str, Any]]:
        direct = getattr(self._repo, "fulltext_search", None)
        if callable(direct) and type(self._repo).__name__ == "SQLiteGraphStore":
            return list(direct(name, limit=limit))
        return self._repo.run(
            """
            UNWIND ['Herb','Formula','Pattern','DiseaseTCM','SymptomTCM',
                    'TreatmentMethod','Effect','DrugWM'] AS label
            CALL apoc.cypher.run(
                'MATCH (n:' + label + ') WHERE n.name CONTAINS $name
                 OR ANY(a IN coalesce(n.aliases,[]) WHERE a CONTAINS $name)
                 RETURN $label AS label, n.name AS name,
                        n.toxicity AS toxicity, n.safety_level AS safety_level,
                        n.prov_source_id AS source_id LIMIT $limit',
                {name: $name, limit: $limit, label: label}
            ) YIELD value
            RETURN value.label AS label, value.name AS name,
                   value.toxicity AS toxicity, value.safety_level AS safety_level,
                   value.source_id AS source_id
            """,
            name=name,
            limit=limit,
        )

    def search_evidence(self, query: str, limit: int = 10) -> list[Evidence]:
        return self._retriever.search(query, limit=limit)

    def hybrid_search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        return [ev.model_dump() for ev in self.search_evidence(query, limit=limit)]

    def search_passages(self, query: str, limit: int = 5) -> list[Evidence]:
        """检索权威文献原文片段（图谱 Passage 节点 + curated 权威片段兜底）。"""
        q = query.strip()
        if not q:
            return []
        evs: list[Evidence] = []
        seen: set[str] = set()

        direct = getattr(self._repo, "search_passages", None)
        if callable(direct):
            for row in direct(q, limit=limit):
                pid = str(row["name"])
                if pid in seen:
                    continue
                seen.add(pid)
                evs.append(
                    Evidence(
                        evidence_id=pid,
                        evidence_type="source",
                        entity_label="Passage",
                        entity_name=str(row.get("source_title") or pid),
                        source_id=row.get("source_id") or "src-curator-v0",
                        source_title=row.get("source_title"),
                        locator=row.get("locator"),
                        text=str(row.get("text") or ""),
                    )
                )

        # 结合 curated 原文片段兜底（确保典籍/共识原文随时可引）
        tokens = [t for t in re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,}", q)]
        for item in load_curated_passages(str(self._curated_dir.resolve())):
            pid = str(item["id"])
            if pid in seen:
                continue
            haystack = (
                f"{item.get('target_name', '')} {item.get('source_title', '')} {item['text']}"
            )
            if q in haystack or any(tok in haystack for tok in tokens):
                seen.add(pid)
                evs.append(
                    Evidence(
                        evidence_id=pid,
                        evidence_type="source",
                        entity_label="Passage",
                        entity_name=str(item.get("target_name") or pid),
                        source_id="src-curator-v0",
                        source_title=item.get("source_title"),
                        locator=item.get("locator"),
                        text=str(item["text"]),
                    )
                )
        return evs[: max(1, limit)]

    # ---------- 工具 2：药材详情 ----------

    def get_herb(self, name: str) -> dict[str, Any] | None:
        direct = getattr(self._repo, "get_herb_record", None)
        if callable(direct):
            rec = direct(name)
            return sanitize_herb(rec) if rec is not None else None
        rows = self._repo.run(
            """
            MATCH (h:Herb)
            WHERE h.name = $name OR $name IN coalesce(h.aliases, [])
            OPTIONAL MATCH (h)-[:HAS_EFFECT]->(e:Effect)
            RETURN h.name AS name, h.aliases AS aliases, h.pinyin AS pinyin,
                   h.nature AS nature, h.flavors AS flavors, h.meridians AS meridians,
                   h.toxicity AS toxicity, h.dose_range AS dose_range,
                   h.is_excluded_in_formula AS is_excluded_in_formula,
                   h.prov_source_id AS source_id,
                   collect(DISTINCT e.name) AS effects
            LIMIT 1
            """,
            name=name,
        )
        if not rows:
            return None
        record = dict(rows[0])
        record["effects"] = [e for e in record.get("effects", []) if e]
        return sanitize_herb(record)

    # ---------- 工具 3：方剂详情 ----------

    def get_formula(self, name: str) -> dict[str, Any] | None:
        direct = getattr(self._repo, "get_formula_record", None)
        if callable(direct):
            rec = direct(name)
            if rec is None:
                return None
            return sanitize_formula(rec, rec.get("components") or [])
        rel_pattern = TreatsPattern.RELATION_TYPE
        rows = self._repo.run(
            f"""
            MATCH (f:Formula)
            WHERE f.name = $name OR $name IN coalesce(f.aliases, [])
            OPTIONAL MATCH (f)-[c:COMPOSED_OF]->(h:Herb)
            OPTIONAL MATCH (f)-[:{rel_pattern}|TREATS]->(p:Pattern)
            OPTIONAL MATCH (f)-[:TREATS_DISEASE]->(d:DiseaseTCM)
            RETURN f.name AS name, f.efficacy AS efficacy, f.usage AS usage,
                   f.source_book AS source_book, f.safety_level AS safety_level,
                   f.prov_source_id AS source_id,
                   collect(DISTINCT {{herb: h.name, dose: c.dose, unit: c.unit,
                                     raw_dose: c.raw_dose, role: c.role,
                                     toxicity: h.toxicity}}) AS components,
                   collect(DISTINCT p.name) AS patterns,
                   collect(DISTINCT d.name) AS diseases
            LIMIT 1
            """,
            name=name,
        )
        if not rows:
            return None
        record = dict(rows[0])
        components = [c for c in record.get("components", []) if c.get("herb")]
        record["patterns"] = [p for p in record.get("patterns", []) if p]
        record["diseases"] = [d for d in record.get("diseases", []) if d]
        return sanitize_formula(record, components)

    # ---------- 工具 4：辨证 ----------

    def match_patterns(self, symptoms: list[str], topk: int = 5) -> list[dict[str, Any]]:
        normalized = normalize_symptoms(symptoms)
        if not normalized:
            return []
        direct = getattr(self._repo, "match_pattern_rows", None)
        if callable(direct):
            rows = list(direct(normalized, topk=topk))
        else:
            rows = self._repo.run(
                """
                UNWIND $symptoms AS s
                MATCH (p:Pattern)-[hs:HAS_SYMPTOM]->(st:SymptomTCM)
                WHERE st.name = s OR s IN coalesce(st.aliases, [])
                WITH p,
                     sum(CASE WHEN hs.is_primary THEN 2 ELSE 1 END) AS score,
                     collect(DISTINCT CASE WHEN hs.is_primary THEN st.name END) AS primary_hits,
                     collect(DISTINCT CASE WHEN hs.is_primary THEN null ELSE st.name END)
                         AS secondary_hits
                OPTIONAL MATCH (p)-[all_hs:HAS_SYMPTOM]->(all_st:SymptomTCM)
                WITH p, score, primary_hits, secondary_hits,
                     sum(CASE WHEN all_hs.is_primary THEN 2 ELSE 1 END) AS max_score,
                     collect(DISTINCT CASE WHEN all_hs.is_primary THEN all_st.name END)
                         AS all_primary
                RETURN p.name AS pattern,
                       score,
                       max_score,
                       [x IN primary_hits WHERE x IS NOT NULL] AS primary_hits,
                       [x IN secondary_hits WHERE x IS NOT NULL] AS secondary_hits,
                       [x IN all_primary WHERE x IS NOT NULL AND NOT x IN primary_hits]
                           AS missing_primary,
                       p.prov_source_id AS source_id
                ORDER BY size([x IN primary_hits WHERE x IS NOT NULL]) > 0 DESC, score DESC
                LIMIT $topk
                """,
                symptoms=normalized,
                topk=topk,
            )
        results: list[dict[str, Any]] = []
        for row in rows:
            primary_hits = [x for x in row.get("primary_hits", []) if x]
            secondary_hits = [x for x in row.get("secondary_hits", []) if x]
            missing_primary = [x for x in row.get("missing_primary", []) if x]
            raw_score = float(row.get("score") or 0)
            max_score = float(row.get("max_score") or 0)
            norm = (
                round(min(1.0, raw_score / max_score), 3)
                if max_score > 0
                else round(min(1.0, raw_score / max(raw_score, 6.0)), 3)
            )
            results.append(
                {
                    "pattern": row["pattern"],
                    "score": row["score"],
                    "normalized_score": norm,
                    "meets_primary_gate": bool(primary_hits),
                    "primary_hits": primary_hits,
                    "secondary_hits": secondary_hits,
                    "missing_primary": missing_primary,
                    "source_id": row.get("source_id"),
                }
            )
        results.sort(
            key=lambda r: (bool(r["meets_primary_gate"]), float(r["score"])),
            reverse=True,
        )
        return results[:topk]

    # ---------- 工具 5：配伍禁忌 ----------

    def check_contraindications(self, herbs: list[str]) -> dict[str, Any]:
        direct = getattr(self._repo, "check_contraindication_rows", None)
        if callable(direct):
            bundle = direct(herbs)
            contra_rows = bundle["contra"]
            pregnancy_rows = bundle["pregnancy"]
            toxicity_rows = bundle["toxicity"]
        else:
            contra_rows = self._repo.run(
                """
                UNWIND $herbs AS a
                UNWIND $herbs AS b
                MATCH (x:Herb {name: a})-[c:CONTRAINDICATED_WITH]-(y:Herb {name: b})
                WHERE a < b
                RETURN a, b, c.type AS contra_type, c.verse AS verse
                """,
                herbs=herbs,
            )
            pregnancy_rows = self._repo.run(
                """
                UNWIND $herbs AS a
                MATCH (h:Herb {name: a})-[p:PREGNANCY_CONTRA]->()
                RETURN a, p.level AS level
                """,
                herbs=herbs,
            )
            toxicity_rows = self._repo.run(
                """
                UNWIND $herbs AS a
                MATCH (h:Herb {name: a})
                WHERE h.toxicity IN ['有毒', '大毒']
                RETURN a, h.toxicity AS toxicity
                """,
                herbs=herbs,
            )
        conflicts = [
            {
                "herb_a": r["a"],
                "herb_b": r["b"],
                "type": r.get("contra_type"),
                "verse": r.get("verse"),
            }
            for r in contra_rows
        ]
        pregnancy = [{"herb": r["a"], "level": r.get("level")} for r in pregnancy_rows]
        toxicity = [{"herb": r["a"], "toxicity": r.get("toxicity")} for r in toxicity_rows]
        return {
            "has_conflicts": bool(conflicts),
            "conflicts": conflicts,
            "pregnancy_warnings": pregnancy,
            "toxicity_warnings": toxicity,
        }

    # ---------- 工具 6：中西药相互作用核验（Ontology v1.0） ----------

    def check_herb_drug_interactions(
        self, herbs: list[str], western_drugs: list[str]
    ) -> list[dict[str, Any]]:
        """检查中药与西药联用相互作用（图谱 INTERACTS_WITH + curated 安全表双保险）。"""
        clean_herbs = [h.strip() for h in herbs if h.strip()]
        clean_drugs = [d.strip() for d in western_drugs if d.strip()]
        if not clean_herbs or not clean_drugs:
            return []

        hits: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()

        direct = getattr(self._repo, "check_herb_drug_rows", None)
        if callable(direct):
            graph_rows = list(direct(clean_herbs, clean_drugs))
        else:
            graph_rows = self._repo.run(
                """
                UNWIND $herbs AS hname
                UNWIND $drugs AS dname
                MATCH (h:Herb {name: hname})-[r:INTERACTS_WITH]->(d:DrugWM)
                WHERE d.name = dname
                   OR toLower(coalesce(d.en_name, '')) = toLower(dname)
                   OR any(a IN coalesce(d.aliases, []) WHERE toLower(a) = toLower(dname))
                RETURN h.name AS herb, d.name AS drug_wm, r.severity AS severity,
                       r.mechanism AS mechanism, r.clinical_action AS clinical_action,
                       r.evidence_grade AS evidence_grade
                """,
                herbs=clean_herbs,
                drugs=clean_drugs,
            )

        for r in graph_rows:
            key = (str(r["herb"]), str(r["drug_wm"]))
            if key not in seen:
                seen.add(key)
                hits.append(dict(r))

        # 确定性 curated 临床安全表兜底（即使图谱未加载该边也不漏检）
        herb_set = set(clean_herbs)
        drug_lower = {d.lower() for d in clean_drugs}
        for row in load_curated_drug_interactions(str(self._curated_dir.resolve())):
            if row["herb"] in herb_set and (row["drug_tokens"] & drug_lower):
                key = (row["herb"], row["drug_wm"])
                if key not in seen:
                    seen.add(key)
                    hits.append(
                        {
                            "herb": row["herb"],
                            "drug_wm": row["drug_wm"],
                            "severity": row["severity"],
                            "mechanism": row["mechanism"],
                            "clinical_action": row["clinical_action"],
                            "evidence_grade": row["evidence_grade"],
                        }
                    )

        order = {"contraindicated": 0, "major": 1, "moderate": 2, "minor": 3}
        hits.sort(key=lambda item: order.get(str(item.get("severity")), 9))
        return hits

    # ---------- 工具 7：五重确定性处方安全核验 ----------

    def audit_prescription(
        self,
        herbs: list[str],
        *,
        western_drugs: list[str] | None = None,
        patient_pregnant: bool = False,
    ) -> dict[str, Any]:
        """五重确定性处方安全核验：L1 严格毒药 + 十八反十九畏 + 中西药相互作用 + 妊娠 + L2 毒性。"""
        cleaned = [h.strip() for h in herbs if h.strip()]
        clean_drugs = [d.strip() for d in (western_drugs or []) if d.strip()]
        toxic_table = load_toxic_exclusion(self._curated_dir)
        strict_l1 = l1_strict_names(toxic_table)
        l1_blocked = sorted({h for h in cleaned if h in strict_l1})

        contra = self.check_contraindications(cleaned)
        conflicts = contra["conflicts"]
        pregnancy_warnings = contra["pregnancy_warnings"]
        toxicity_warnings = list(contra["toxicity_warnings"])
        drug_interactions = self.check_herb_drug_interactions(cleaned, clean_drugs)

        known_tox = {t["herb"] for t in toxicity_warnings}
        for herb in cleaned:
            row = toxic_table.get(herb)
            if (
                row
                and row.get("toxicity_grade") in ("有毒", "大毒")
                and herb not in known_tox
            ):
                toxicity_warnings.append({"herb": herb, "toxicity": row["toxicity_grade"]})
                known_tox.add(herb)

        rules: list[str] = []
        masked_fields: list[str] = []
        level: str = "safe"

        if l1_blocked:
            level = "blocked"
            rules.append("l1_raw_toxic_exclusion")
            masked_fields.extend(["dose", "usage"])
        if conflicts:
            level = "blocked"
            rules.append("contraindication_18_19")
        if drug_interactions:
            severities = {str(item.get("severity")) for item in drug_interactions}
            if "contraindicated" in severities:
                level = "blocked"
                rules.append("herb_drug_contraindicated")
            else:
                if level == "safe":
                    level = "caution"
                rules.append("herb_drug_interaction_warning")
        if pregnancy_warnings:
            if patient_pregnant and any(
                p.get("level") in ("禁用", "忌用") for p in pregnancy_warnings
            ):
                level = "blocked"
                rules.append("pregnancy_forbidden")
            else:
                if level == "safe":
                    level = "caution"
                rules.append("pregnancy_warning")
        if toxicity_warnings:
            if level == "safe":
                level = "caution"
            rules.append("toxic_herb_dose_masking")
            masked_fields.extend(["dose", "usage"])

        summary_parts: list[str] = []
        if l1_blocked:
            summary_parts.append(
                f"命中 L1 严禁生品/无炮制毒性品种：{'、'.join(l1_blocked)}（国务院令第23号）"
            )
        if conflicts:
            pairs = "；".join(
                f"{c['herb_a']}+{c['herb_b']}({c.get('type') or '配伍禁忌'})" for c in conflicts
            )
            summary_parts.append(f"存在绝对配伍禁忌：{pairs}")
        if drug_interactions:
            inter_str = "；".join(
                f"{i['herb']}+{i['drug_wm']}[{i['severity']}]:{i['clinical_action']}"
                for i in drug_interactions
            )
            summary_parts.append(f"中西药相互作用预警：{inter_str}")
        if pregnancy_warnings:
            pw = "、".join(f"{p['herb']}({p.get('level')})" for p in pregnancy_warnings)
            summary_parts.append(f"妊娠注意：{pw}")
        if toxicity_warnings:
            tw = "、".join(f"{t['herb']}({t.get('toxicity')})" for t in toxicity_warnings)
            summary_parts.append(f"含毒性药材：{tw}（剂量与用法须由执业中医师开具）")

        if not summary_parts:
            summary = (
                "未检出 L1 毒药、十八反/十九畏、中西药高危相互作用或妊娠禁忌"
                "（仍需执业中医师确认）。"
            )
            user_msg = None
        else:
            summary = "；".join(summary_parts) + "。"
            user_msg = WARNING_TEMPLATE.format(
                kind="处方",
                toxic_list="、".join(
                    sorted(set(l1_blocked) | {t["herb"] for t in toxicity_warnings})
                )
                or "风险配伍/相互作用",
            )

        decision = SafetyDecision(
            level=level,  # type: ignore[arg-type]
            rules=sorted(set(rules)),
            masked_fields=sorted(set(masked_fields)),
            requires_clinician=level in ("caution", "blocked"),
            user_message=user_msg,
        )

        evidence: list[Evidence] = []
        for h in l1_blocked:
            evidence.append(
                Evidence(
                    evidence_id=f"rule:l1_toxic:{h}",
                    evidence_type="rule",
                    entity_label="Herb",
                    entity_name=h,
                    source_id="src-curator-v0",
                    text=f"L1 毒性排除清单：{h}",
                )
            )
        for c in conflicts:
            contra_text = (
                f"{c['herb_a']} 与 {c['herb_b']} {c.get('type', '禁忌')} {c.get('verse') or ''}"
            ).strip()
            evidence.append(
                Evidence(
                    evidence_id=f"relation:CONTRAINDICATED_WITH:{c['herb_a']}-{c['herb_b']}",
                    evidence_type="relation",
                    entity_label="Herb",
                    entity_name=f"{c['herb_a']}/{c['herb_b']}",
                    source_id="src-curator-v0",
                    text=contra_text,
                )
            )
        for inter in drug_interactions:
            evidence.append(
                Evidence(
                    evidence_id=f"relation:INTERACTS_WITH:{inter['herb']}-{inter['drug_wm']}",
                    evidence_type="relation",
                    entity_label="DrugWM",
                    entity_name=f"{inter['herb']}/{inter['drug_wm']}",
                    source_id="src-curator-v0",
                    text=(
                        f"{inter['herb']} + {inter['drug_wm']} [{inter['severity']}]："
                        f"{inter['mechanism']}（{inter['clinical_action']}）"
                    ),
                )
            )
        for t in toxicity_warnings:
            evidence.append(
                Evidence(
                    evidence_id=f"entity:Herb:{t['herb']}",
                    evidence_type="entity",
                    entity_label="Herb",
                    entity_name=t["herb"],
                    text=f"{t['herb']}（{t.get('toxicity')}）",
                )
            )

        return {
            "herbs": cleaned,
            "western_drugs": clean_drugs,
            "safety": decision.model_dump(),
            "l1_blocked": l1_blocked,
            "conflicts": conflicts,
            "drug_interactions": drug_interactions,
            "pregnancy_warnings": pregnancy_warnings,
            "toxicity_warnings": toxicity_warnings,
            "summary": summary,
            "evidence": [e.model_dump() for e in evidence],
        }

    # ---------- 工具 8：只读 Cypher ----------

    def run_cypher(self, query: str, limit_rows: int = 50) -> list[dict[str, Any]]:
        if not self._allow_raw_cypher:
            raise PermissionError("生产 Agent 未开放原始 Cypher，请使用领域检索工具")
        normalized = " ".join(query.strip().split())
        first_word = normalized.split(" ", 1)[0].upper() if normalized else ""
        if first_word not in _READONLY_ALLOWED:
            raise ValueError(f"仅允许只读查询（白名单：{_READONLY_ALLOWED}），拒绝执行")
        upper = f" {normalized.upper()} "
        for keyword in _FORBIDDEN_KEYWORDS:
            if keyword in upper:
                raise ValueError(f"检测到写操作关键词 {keyword}，仅允许只读查询")
        rows = self._repo.run(query)
        return sanitize_cypher_rows(rows[:limit_rows])


# ---------- 工具输出 → 统一 Evidence / SafetyDecision 抽取 ----------


def extract_tool_evidence(tool_name: str, result: Any) -> list[Evidence]:
    """从任意工具返回的结构化数据提取可回溯 Evidence。"""
    out: list[Evidence] = []
    if result is None:
        return out
    if tool_name == "get_herb" and isinstance(result, dict) and result.get("name"):
        name = str(result["name"])
        effects = "、".join(result.get("effects") or [])
        out.append(
            Evidence(
                evidence_id=f"entity:Herb:{name}",
                evidence_type="entity",
                entity_label="Herb",
                entity_name=name,
                source_id=result.get("source_id"),
                text=f"{name}｜性味：{result.get('nature') or '—'}｜功效：{effects or '—'}",
                metadata={"toxicity": result.get("toxicity")},
            )
        )
    elif tool_name == "get_formula" and isinstance(result, dict) and result.get("name"):
        name = str(result["name"])
        out.append(
            Evidence(
                evidence_id=f"entity:Formula:{name}",
                evidence_type="entity",
                entity_label="Formula",
                entity_name=name,
                source_id=result.get("source_id"),
                text=f"{name}｜功用：{result.get('efficacy') or '—'}",
                metadata={"safety_level": result.get("safety_level")},
            )
        )
    elif tool_name == "match_patterns" and isinstance(result, list):
        for r in result[:5]:
            if isinstance(r, dict) and r.get("pattern"):
                pat = str(r["pattern"])
                out.append(
                    Evidence(
                        evidence_id=f"entity:Pattern:{pat}",
                        evidence_type="entity",
                        entity_label="Pattern",
                        entity_name=pat,
                        source_id=r.get("source_id") or "src-curator-v0",
                        score=float(r["normalized_score"])
                        if r.get("normalized_score") is not None
                        else None,
                        text=f"证候：{pat}｜主症命中：{'、'.join(r.get('primary_hits') or [])}",
                    )
                )
    elif tool_name == "check_contraindications" and isinstance(result, dict):
        for c in result.get("conflicts") or []:
            out.append(
                Evidence(
                    evidence_id=f"relation:CONTRAINDICATED_WITH:{c['herb_a']}-{c['herb_b']}",
                    evidence_type="relation",
                    entity_label="Herb",
                    entity_name=f"{c['herb_a']}/{c['herb_b']}",
                    source_id="src-curator-v0",
                    text=f"{c['herb_a']} 与 {c['herb_b']} {c.get('type') or '配伍禁忌'}",
                )
            )
        for t in result.get("toxicity_warnings") or []:
            out.append(
                Evidence(
                    evidence_id=f"entity:Herb:{t['herb']}",
                    evidence_type="entity",
                    entity_label="Herb",
                    entity_name=t["herb"],
                    text=f"{t['herb']}（{t.get('toxicity')}）",
                )
            )
    elif tool_name == "check_herb_drug_interactions" and isinstance(result, list):
        for inter in result:
            if isinstance(inter, dict) and inter.get("herb") and inter.get("drug_wm"):
                out.append(
                    Evidence(
                        evidence_id=f"relation:INTERACTS_WITH:{inter['herb']}-{inter['drug_wm']}",
                        evidence_type="relation",
                        entity_label="DrugWM",
                        entity_name=f"{inter['herb']}/{inter['drug_wm']}",
                        source_id="src-curator-v0",
                        text=(
                            f"{inter['herb']} + {inter['drug_wm']} [{inter.get('severity')}]："
                            f"{inter.get('mechanism') or ''}"
                        ),
                    )
                )
    elif tool_name == "audit_prescription" and isinstance(result, dict):
        for raw_ev in result.get("evidence") or []:
            out.append(Evidence.model_validate(raw_ev))
    elif tool_name in ("search_entities", "hybrid_search", "search_passages") and isinstance(
        result, list
    ):
        for item in result[:8]:
            if isinstance(item, Evidence):
                out.append(item)
            elif isinstance(item, dict) and "evidence_id" in item:
                out.append(Evidence.model_validate(item))
            elif isinstance(item, dict) and item.get("name"):
                lb = str(item.get("label") or "Unknown")
                nm = str(item["name"])
                out.append(
                    Evidence(
                        evidence_id=f"entity:{lb}:{nm}",
                        evidence_type="entity",
                        entity_label=lb,
                        entity_name=nm,
                        source_id=item.get("source_id"),
                        text=nm,
                    )
                )
    return out


def extract_tool_safety(tool_name: str, result: Any) -> SafetyDecision:
    """从工具返回值提取确定性安全决策。"""
    if result is None:
        return SafetyDecision(level="unknown")
    if tool_name == "audit_prescription" and isinstance(result, dict) and result.get("safety"):
        return SafetyDecision.model_validate(result["safety"])
    if tool_name == "check_herb_drug_interactions" and isinstance(result, list):
        if not result:
            return SafetyDecision(level="safe")
        sevs = {str(r.get("severity")) for r in result if isinstance(r, dict)}
        if "contraindicated" in sevs:
            return SafetyDecision(
                level="blocked",
                rules=["herb_drug_contraindicated"],
                requires_clinician=True,
                user_message="检测到中西药绝对禁忌联用，严禁自行同服，请立即咨询医师或药师。",
            )
        return SafetyDecision(
            level="caution",
            rules=["herb_drug_interaction_warning"],
            requires_clinician=True,
            user_message="检测到中西药临床相互作用风险，请由执业医师或临床药师评估监测。",
        )
    if isinstance(result, dict):
        if result.get("_safety_warning"):
            return SafetyDecision(
                level="caution",
                rules=["dose_masking"],
                masked_fields=["dose", "dose_range", "usage"],
                requires_clinician=True,
                user_message=str(result["_safety_warning"]),
            )
        if tool_name == "check_contraindications":
            if result.get("has_conflicts"):
                return SafetyDecision(
                    level="blocked",
                    rules=["contraindication_18_19"],
                    requires_clinician=True,
                    user_message="检测到绝对配伍禁忌（十八反/十九畏），严禁同用，请由执业中医师调整处方。",
                )
            if result.get("pregnancy_warnings") or result.get("toxicity_warnings"):
                return SafetyDecision(
                    level="caution",
                    rules=["pregnancy_or_toxicity_warning"],
                    masked_fields=["dose", "usage"] if result.get("toxicity_warnings") else [],
                    requires_clinician=True,
                    user_message="存在妊娠或毒性提示，请由执业中医师评估后使用。",
                )
            return SafetyDecision(level="safe")
        if tool_name in ("get_herb", "get_formula"):
            return SafetyDecision(level="safe")
    if tool_name == "match_patterns" and isinstance(result, list) and result:
        return SafetyDecision(
            level="caution",
            rules=["clinical_syndromic_reference_only"],
            requires_clinician=True,
            user_message="辨证结果仅供知识参考，不构成诊疗结论，请由执业中医师面诊确认。",
        )
    return SafetyDecision(level="unknown")
