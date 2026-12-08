# ===================================================================
# 文件：repo.py
# 用途：Neo4j 图数据库仓储层，封装节点/关系 UNWIND 批量写入、版本发布与检索
# 所属层级：graphdb 层（C9/C10 · 数据访问层，被 agent 工具层与 pipeline 层依赖）
# 核心功能：
#   - driver 管理、连接校验、上下文自动关闭
#   - UNWIND 批量幂等 MERGE（按 label/rel_type 分组，支持 dataset_version 标记）
#   - 全文检索（CJK fulltext）与 HNSW 向量检索、批量嵌入写回（reindex）
#   - DatasetRelease 版本记录与活跃版本查询
# ===================================================================

"""Neo4j 仓储层（C9/C10）：driver 管理 + UNWIND 批量 MERGE + 向量/全文检索。"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from neo4j import Driver as Neo4jDriver
from neo4j import GraphDatabase

from tcm_kg.core.logging import get_logger

logger = get_logger(__name__)

_IDENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,60}$")

# 实体单条/批量 MERGE Cypher 模板
_ENTITY_CYPHER = """
MERGE (n:{label} {{name: $name}})
ON CREATE SET n += $props, n.created_at = datetime()
ON MATCH  SET n += $props
"""

_ENTITY_BATCH_CYPHER = """
UNWIND $rows AS row
MERGE (n:{label} {{name: row.name}})
ON CREATE SET n += row.props, n.created_at = datetime()
ON MATCH  SET n += row.props
"""

# 关系单条/批量 MERGE Cypher 模板
_RELATION_CYPHER = """
MATCH (a:{start_label} {{name: $start_name}})
MATCH (b:{end_label} {{name: $end_name}})
MERGE (a)-[r:{rel_type}]->(b)
ON CREATE SET r += $props
ON MATCH  SET r += $props
RETURN count(r) AS matched
"""

_RELATION_BATCH_CYPHER = """
UNWIND $rows AS row
MATCH (a:{start_label} {{name: row.start_name}})
MATCH (b:{end_label} {{name: row.end_name}})
MERGE (a)-[r:{rel_type}]->(b)
ON CREATE SET r += row.props
ON MATCH  SET r += row.props
"""

_EMBEDDING_BATCH_CYPHER = """
UNWIND $rows AS row
MATCH (n:{label} {{name: row.name}})
SET n.embedding = row.embedding, n.embedding_text = row.text
"""

VECTOR_INDEX_BY_LABEL: dict[str, str] = {
    "Herb": "herb_embedding_vector",
    "Formula": "formula_embedding_vector",
    "Pattern": "pattern_embedding_vector",
    "SymptomTCM": "symptom_tcm_embedding_vector",
    "Effect": "effect_embedding_vector",
    "Passage": "passage_embedding_vector",
}


def _validate_identifier(value: str, kind: str) -> str:
    """校验动态标签/关系类型标识符，防止 Cypher 注入。"""
    if not _IDENT_RE.fullmatch(value):
        raise ValueError(f"非法 Cypher {kind} 标识符：{value!r}")
    return value


class Neo4jRepo:
    """Neo4j 写入/查询仓储（参数化 UNWIND Cypher，防注入）。"""

    def __init__(self, uri: str, user: str, password: str, database: str = "neo4j"):
        self._driver: Neo4jDriver = GraphDatabase.driver(
            uri,
            auth=(user, password),
            notifications_disabled_classifications=["UNRECOGNIZED"],
        )
        self._database = database
        self._driver.verify_connectivity()

    def close(self) -> None:
        self._driver.close()

    def ping(self) -> bool:
        """轻量依赖探针；不读取业务数据。"""
        try:
            self._driver.verify_connectivity()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("neo4j_not_ready", error=str(exc)[:200])
            return False

    def __enter__(self) -> Neo4jRepo:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ---------- 单条写入 ----------

    def merge_entity(self, label: str, name: str, props: dict[str, Any]) -> None:
        """MERGE 实体（幂等）。"""
        safe_label = _validate_identifier(label, "label")
        with self._driver.session(database=self._database) as session:
            session.execute_write(
                lambda tx: tx.run(
                    _ENTITY_CYPHER.format(label=safe_label),
                    name=name,
                    props=props,
                ).consume()
            )

    def merge_relation(
        self,
        start_label: str,
        start_name: str,
        end_label: str,
        end_name: str,
        rel_type: str,
        props: dict[str, Any],
    ) -> bool:
        """MERGE 边（两端存在才建；返回是否实际命中两端节点）。"""
        s_label = _validate_identifier(start_label, "start_label")
        e_label = _validate_identifier(end_label, "end_label")
        r_type = _validate_identifier(rel_type, "rel_type")
        with self._driver.session(database=self._database) as session:
            matched: int = session.execute_write(
                lambda tx: int(
                    (
                        tx.run(
                            _RELATION_CYPHER.format(
                                start_label=s_label, end_label=e_label, rel_type=r_type
                            ),
                            start_name=start_name,
                            end_name=end_name,
                            props=props,
                        ).single()
                        or {"matched": 0}
                    )["matched"]
                )
            )
            return matched > 0

    # ---------- 查询与检索 ----------

    def run(self, query: str, **params: Any) -> list[dict[str, Any]]:
        with self._driver.session(database=self._database) as session:
            return [dict(record) for record in session.run(query, **params)]

    def counts_by_label(self) -> dict[str, int]:
        records = self.run(
            "MATCH (n) WHERE NOT n:DatasetRelease RETURN labels(n)[0] AS label, count(*) AS cnt"
        )
        return {r["label"]: r["cnt"] for r in records}

    def counts_by_rel(self) -> dict[str, int]:
        records = self.run("MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS cnt")
        return {r["t"]: r["cnt"] for r in records}

    def active_dataset_version(self) -> str | None:
        """查询当前活跃的数据发布版本号。"""
        try:
            rows = self.run(
                "MATCH (d:DatasetRelease {active: true}) "
                "RETURN d.version AS version ORDER BY d.published_at DESC LIMIT 1"
            )
            if rows and rows[0].get("version"):
                return str(rows[0]["version"])
        except Exception as exc:  # noqa: BLE001
            logger.debug("dataset_version_lookup_failed", error=str(exc)[:120])
        return None

    def record_release(
        self,
        version: str,
        *,
        profile: str = "research",
        stats: dict[str, Any] | None = None,
    ) -> None:
        """记录版本化数据发布并切换为活跃版本。"""
        with self._driver.session(database=self._database) as session:
            session.execute_write(
                lambda tx: tx.run(
                    "MATCH (old:DatasetRelease {active: true}) SET old.active = false",
                ).consume()
            )
            session.execute_write(
                lambda tx: tx.run(
                    """
                    MERGE (d:DatasetRelease {version: $version})
                    SET d.active = true,
                        d.profile = $profile,
                        d.published_at = datetime(),
                        d.entity_count = $entity_count,
                        d.relation_count = $relation_count
                    """,
                    version=version,
                    profile=profile,
                    entity_count=int((stats or {}).get("entities", 0)),
                    relation_count=int((stats or {}).get("relations", 0)),
                ).consume()
            )

    def fulltext_search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """基于 CJK 全文索引检索实体（name/aliases/pinyin）。"""
        safe_limit = max(1, min(int(limit), 100))
        return self.run(
            """
            CALL db.index.fulltext.queryNodes('entity_name_fulltext', $q)
            YIELD node, score
            RETURN labels(node)[0] AS label,
                   node.name AS name,
                   node.toxicity AS toxicity,
                   node.safety_level AS safety_level,
                   node.prov_source_id AS source_id,
                   coalesce(node.efficacy, node.nature, node.name) AS text,
                   score
            ORDER BY score DESC
            LIMIT $limit
            """,
            q=query,
            limit=safe_limit,
        )

    def vector_search(
        self,
        embedding: list[float],
        *,
        labels: tuple[str, ...] | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """跨核心实体 HNSW 向量索引执行余弦 KNN 召回并合并排序。"""
        safe_limit = max(1, min(int(limit), 100))
        target_labels = labels or tuple(VECTOR_INDEX_BY_LABEL.keys())
        hits: list[dict[str, Any]] = []
        for label in target_labels:
            index_name = VECTOR_INDEX_BY_LABEL.get(label)
            if not index_name:
                continue
            rows = self.run(
                """
                CALL db.index.vector.queryNodes($index_name, $k, $embedding)
                YIELD node, score
                RETURN labels(node)[0] AS label,
                       node.name AS name,
                       node.toxicity AS toxicity,
                       node.safety_level AS safety_level,
                       node.prov_source_id AS source_id,
                       coalesce(node.embedding_text, node.name) AS text,
                       score
                """,
                index_name=index_name,
                k=safe_limit,
                embedding=embedding,
            )
            hits.extend(rows)
        hits.sort(key=lambda r: float(r.get("score") or 0.0), reverse=True)
        return hits[:safe_limit]

    def fetch_indexable_entities(
        self, labels: tuple[str, ...] | None = None
    ) -> list[dict[str, Any]]:
        """拉取需构建向量索引的实体属性及关联功效/组成摘要。"""
        target_labels = list(labels or tuple(VECTOR_INDEX_BY_LABEL.keys()))
        for lb in target_labels:
            _validate_identifier(lb, "label")
        return self.run(
            """
            MATCH (n)
            WHERE any(lb IN $labels WHERE lb IN labels(n))
            OPTIONAL MATCH (n)-[:HAS_EFFECT]->(e:Effect)
            RETURN labels(n)[0] AS label,
                   n.name AS name,
                   coalesce(n.aliases, []) AS aliases,
                   n.pinyin AS pinyin,
                   n.nature AS nature,
                   coalesce(n.flavors, []) AS flavors,
                   coalesce(n.meridians, []) AS meridians,
                   n.efficacy AS efficacy,
                   collect(DISTINCT e.name) AS effects
            """,
            labels=target_labels,
        )

    def upsert_embeddings(
        self, label: str, items: list[dict[str, Any]], batch_size: int = 500
    ) -> int:
        """批量写回节点 embedding 向量与语义卡文本。"""
        safe_label = _validate_identifier(label, "label")
        updated = 0
        for start in range(0, len(items), batch_size):
            batch = items[start : start + batch_size]
            with self._driver.session(database=self._database) as session:
                session.execute_write(self._write_embedding_batch, safe_label, batch)
            updated += len(batch)
        return updated

    @classmethod
    def _write_embedding_batch(cls, tx: Any, label: str, batch: list[dict[str, Any]]) -> None:
        tx.run(_EMBEDDING_BATCH_CYPHER.format(label=label), rows=batch).consume()

    def apply_constraints(self, cypher_script: str) -> int:
        """执行 init_constraints.cypher（逐语句，忽略注释行）。"""
        statements = [s.strip() for s in cypher_script.split(";") if s.strip()]
        applied = 0
        for stmt in statements:
            clean = "\n".join(
                line for line in stmt.splitlines() if not line.strip().startswith("//")
            ).strip()
            if clean:
                with self._driver.session(database=self._database) as session:
                    session.run(clean).consume()
                applied += 1
        return applied

    # ---------- 批量加载（UNWIND 优化） ----------

    def load_envelopes(
        self,
        envelopes: Iterable[dict[str, Any]],
        batch_size: int = 500,
        *,
        dataset_version: str | None = None,
        profile: str = "research",
    ) -> dict[str, int]:
        """批量加载 envelope 流（按 label/rel_type 分组 UNWIND MERGE）。"""
        envelopes_list = list(envelopes)
        entities_by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
        relations_by_key: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)

        for env in envelopes_list:
            if env["kind"] == "entity":
                label = _validate_identifier(str(env["label"]), "label")
                props = self._flatten_props(env["record"], dataset_version=dataset_version)
                entities_by_label[label].append({"name": env["record"]["name"], "props": props})
            elif env["kind"] == "relation":
                record = env["record"]
                start, end = record["start"], record["end"]
                key = (
                    _validate_identifier(str(start["label"]), "start_label"),
                    _validate_identifier(str(end["label"]), "end_label"),
                    _validate_identifier(str(env["type"]), "rel_type"),
                )
                props = self._flatten_props(record, dataset_version=dataset_version)
                relations_by_key[key].append(
                    {
                        "start_name": start["name"],
                        "end_name": end["name"],
                        "props": props,
                    }
                )

        stats = {"entities": 0, "relations": 0}
        for label, rows in entities_by_label.items():
            for start in range(0, len(rows), batch_size):
                batch = rows[start : start + batch_size]
                with self._driver.session(database=self._database) as session:
                    session.execute_write(self._write_entity_batch, label, batch)
                stats["entities"] += len(batch)

        for (start_label, end_label, rel_type), rows in relations_by_key.items():
            for start in range(0, len(rows), batch_size):
                batch = rows[start : start + batch_size]
                with self._driver.session(database=self._database) as session:
                    session.execute_write(
                        self._write_relation_batch, start_label, end_label, rel_type, batch
                    )
                stats["relations"] += len(batch)

        if dataset_version:
            self.record_release(dataset_version, profile=profile, stats=stats)

        logger.info("load_done", dataset_version=dataset_version, **stats)
        return stats

    @staticmethod
    def _flatten_props(
        record: dict[str, Any], *, dataset_version: str | None = None
    ) -> dict[str, Any]:
        """envelope record → 节点/关系属性（剔除 name/start/end/provenance，展平 prov_*）。"""
        record = dict(record)
        provenance = record.pop("provenance", {})
        record.pop("start", None)
        record.pop("end", None)
        record.pop("name", None)
        props: dict[str, Any] = {
            **record,
            "prov_source_id": provenance.get("source_id"),
            "prov_method": provenance.get("method"),
            "prov_confidence": provenance.get("confidence"),
        }
        if dataset_version is not None:
            props["dataset_version"] = dataset_version
        return props

    @classmethod
    def _write_entity_batch(cls, tx: Any, label: str, batch: list[dict[str, Any]]) -> None:
        tx.run(_ENTITY_BATCH_CYPHER.format(label=label), rows=batch).consume()

    @classmethod
    def _write_relation_batch(
        cls,
        tx: Any,
        start_label: str,
        end_label: str,
        rel_type: str,
        batch: list[dict[str, Any]],
    ) -> None:
        tx.run(
            _RELATION_BATCH_CYPHER.format(
                start_label=start_label, end_label=end_label, rel_type=rel_type
            ),
            rows=batch,
        ).consume()


def build_repo_from_settings() -> Neo4jRepo:
    """从配置构造（连接失败抛异常由 CLI 提示）。"""
    from tcm_kg.core.settings import load_neo4j_settings

    cfg = load_neo4j_settings()
    return Neo4jRepo(
        uri=cfg.uri,
        user=cfg.user,
        password=cfg.password.get_secret_value(),
        database=cfg.database,
    )
