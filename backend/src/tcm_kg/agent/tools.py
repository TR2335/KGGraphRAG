"""E1 Agent 工具集（六工具）：图谱查询 → 消毒后结构化输出。

工具（MASTER_PLAN E1 最小集）：
- search_entities(name)：全文/精确检索（name + aliases）；
- get_herb(name)：药材详情（性味归经毒性，经 sanitize_herb）；
- get_formula(name)：方剂详情 + 组成（经 sanitize_formula，含剂量消毒）；
- match_patterns(symptoms)：辨证（ADR-012：主症必配 + 次症加权 Cypher）；
- check_contraindications(herbs)：配伍禁忌（十八反/十九畏/妊娠）；
- run_cypher(query)：text2cypher 只读执行（E1.7 兜底消毒 + 白名单校验）。

工具返回 dict（供 LLM 与 API 复用）；repo 注入（测试用 FakeRepo）。
"""

from typing import Any, Protocol

from tcm_kg.agent.sanitizer import sanitize_cypher_rows, sanitize_formula, sanitize_herb
from tcm_kg.core.logging import get_logger

logger = get_logger(__name__)

# run_cypher 白名单（只读首子句）与全串危险关键词（E1.7 旁路防护）
_READONLY_ALLOWED = (
    "MATCH",
    "RETURN",
    "WITH",
    "UNWIND",
    "OPTIONAL",
)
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


class GraphRepo(Protocol):
    """工具层依赖的最小 repo 协议（Neo4jRepo 实现；测试 FakeRepo）。"""

    def run(self, query: str, **params: Any) -> list[dict[str, Any]]: ...


class AgentTools:
    """六工具实现（图谱查询 + 安全消毒）。"""

    def __init__(self, repo: GraphRepo):
        self._repo = repo

    # ---------- 工具 1：实体检索 ----------

    def search_entities(self, name: str, limit: int = 10) -> list[dict[str, Any]]:
        """按名称/别名检索实体（含毒性与安全级标记）。"""
        rows = self._repo.run(
            """
            UNWIND ['Herb','Formula','Pattern','DiseaseTCM','SymptomTCM',
                    'TreatmentMethod','Effect'] AS label
            CALL apoc.cypher.run(
                'MATCH (n:' + label + ') WHERE n.name CONTAINS $name
                 OR ANY(a IN coalesce(n.aliases,[]) WHERE a CONTAINS $name)
                 RETURN label AS label, n.name AS name,
                        n.toxicity AS toxicity, n.safety_level AS safety_level LIMIT $limit',
                {name: $name, limit: $limit}
            ) YIELD value
            RETURN value.label AS label, value.name AS name,
                   value.toxicity AS toxicity, value.safety_level AS safety_level
            """,
            name=name,
            limit=limit,
        )
        return rows

    # ---------- 工具 2：药材详情 ----------

    def get_herb(self, name: str) -> dict[str, Any] | None:
        """药材详情（性味归经毒性 + 功效），经安全消毒。"""
        rows = self._repo.run(
            """
            MATCH (h:Herb {name: $name})
            OPTIONAL MATCH (h)-[:HAS_EFFECT]->(e:Effect)
            RETURN h.name AS name, h.aliases AS aliases, h.pinyin AS pinyin,
                   h.nature AS nature, h.flavors AS flavors, h.meridians AS meridians,
                   h.toxicity AS toxicity, h.dose_range AS dose_range,
                   h.is_excluded_in_formula AS is_excluded_in_formula,
                   collect(DISTINCT e.name) AS effects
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
        """方剂详情 + 组成（剂量经消毒），含主治证候/疾病。"""
        rows = self._repo.run(
            """
            MATCH (f:Formula {name: $name})
            OPTIONAL MATCH (f)-[c:COMPOSED_OF]->(h:Herb)
            OPTIONAL MATCH (f)-[:TREATS_PATTERN]->(p:Pattern)
            OPTIONAL MATCH (f)-[:TREATS_DISEASE]->(d:DiseaseTCM)
            RETURN f.name AS name, f.efficacy AS efficacy, f.usage AS usage,
                   f.source_book AS source_book, f.safety_level AS safety_level,
                   collect(DISTINCT {herb: h.name, dose: c.dose, unit: c.unit,
                                     raw_dose: c.raw_dose, role: c.role,
                                     toxicity: h.toxicity}) AS components,
                   collect(DISTINCT p.name) AS patterns,
                   collect(DISTINCT d.name) AS diseases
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

    # ---------- 工具 4：辨证（ADR-012） ----------

    def match_patterns(self, symptoms: list[str], topk: int = 5) -> list[dict[str, Any]]:
        """辨证：主症必配 + 次症加权评分（GB/T 16751.2 口径）。

        评分：命中药候主症数 ×2 + 次症数 ×1（归一化到 [0,1]）。
        """
        rows = self._repo.run(
            """
            UNWIND $symptoms AS s
            MATCH (p:Pattern)-[hs:HAS_SYMPTOM]->(st:SymptomTCM {name: s})
            WITH p,
                 sum(CASE WHEN hs.is_primary THEN 2 ELSE 1 END) AS score,
                 collect(CASE WHEN hs.is_primary THEN st.name END) AS primary_hits,
                 collect(CASE WHEN hs.is_primary THEN null ELSE st.name END) AS secondary_hits
            RETURN p.name AS pattern, score,
                   [x IN primary_hits WHERE x IS NOT NULL] AS primary_hits,
                   [x IN secondary_hits WHERE x IS NOT NULL] AS secondary_hits
            ORDER BY score DESC LIMIT $topk
            """,
            symptoms=symptoms,
            topk=topk,
        )
        results = []
        for row in rows:
            results.append(
                {
                    "pattern": row["pattern"],
                    "score": row["score"],
                    "primary_hits": [x for x in row.get("primary_hits", []) if x],
                    "secondary_hits": [x for x in row.get("secondary_hits", []) if x],
                }
            )
        return results

    # ---------- 工具 5：配伍禁忌 ----------

    def check_contraindications(self, herbs: list[str]) -> dict[str, Any]:
        """检查配伍禁忌：十八反/十九畏 + 妊娠禁忌 + 毒性提示。"""
        contra_rows = self._repo.run(
            """
            UNWIND $herbs AS a
            UNWIND $herbs AS b
            MATCH (x:Herb {name: a})-[c:CONTRAINDICATED_WITH]->(y:Herb {name: b})
            WHERE a <> b AND id(x) < id(y)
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

    # ---------- 工具 6：只读 Cypher（text2cypher 兜底） ----------

    def run_cypher(self, query: str, limit_rows: int = 50) -> list[dict[str, Any]]:
        """执行只读 Cypher（白名单 + 危险词全串扫描 + E1.7 兜底消毒）。

        拒绝：首子句不在白名单，或全串含写操作关键词
        （MATCH 开头仍可能携带 DETACH DELETE，必须全串扫描）。
        """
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
