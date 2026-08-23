"""Neo4j 仓储层（C9）：driver 管理 + Cypher MERGE 加载。

设计（MASTER_PLAN C9 + ADR-003/013）：
- 12 类实体 name UNIQUE 约束由 scripts/init_constraints.cypher 建立；
- 实体 MERGE ON CREATE/ON MATCH SET 属性（幂等，重跑节点数不变）；
- 边 MERGE (start)-[r:TYPE]->(end) 按端点去重；
- provenance 展平为 prov_* 前缀属性（图谱内可查询溯源）。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from neo4j import Driver as Neo4jDriver
from neo4j import GraphDatabase

from tcm_kg.core.logging import get_logger

logger = get_logger(__name__)

_ENTITY_CYPHER = """
MERGE (n:{label} {{name: $name}})
ON CREATE SET n += $props, n.created_at = datetime()
ON MATCH  SET n += $props
"""

_RELATION_CYPHER = """
MATCH (a:{start_label} {{name: $start_name}})
MATCH (b:{end_label} {{name: $end_name}})
MERGE (a)-[r:{rel_type}]->(b)
ON CREATE SET r += $props
"""


class Neo4jRepo:
    """Neo4j 写入/查询仓储（参数化 Cypher，防注入）。"""

    def __init__(self, uri: str, user: str, password: str, database: str = "neo4j"):
        self._driver: Neo4jDriver = GraphDatabase.driver(uri, auth=(user, password))
        self._database = database
        self._driver.verify_connectivity()

    def close(self) -> None:
        self._driver.close()

    def __enter__(self) -> Neo4jRepo:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ---------- 单条写入 ----------

    def merge_entity(self, label: str, name: str, props: dict[str, Any]) -> None:
        """MERGE 实体（幂等）。"""
        with self._driver.session(database=self._database) as session:
            session.execute_write(
                lambda tx: tx.run(
                    _ENTITY_CYPHER.format(label=label), name=name, props=props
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
        """MERGE 边（两端存在才建）。"""
        with self._driver.session(database=self._database) as session:
            result = session.execute_write(
                lambda tx: tx.run(
                    _RELATION_CYPHER.format(
                        start_label=start_label, end_label=end_label, rel_type=rel_type
                    ),
                    start_name=start_name,
                    end_name=end_name,
                    props=props,
                ).consume()
            )
            return result.counters.relationships_created >= 0

    # ---------- 查询 ----------

    def run(self, query: str, **params: Any) -> list[dict[str, Any]]:
        with self._driver.session(database=self._database) as session:
            return [dict(record) for record in session.run(query, **params)]

    def counts_by_label(self) -> dict[str, int]:
        records = self.run("MATCH (n) RETURN labels(n)[0] AS label, count(*) AS cnt")
        return {r["label"]: r["cnt"] for r in records}

    def counts_by_rel(self) -> dict[str, int]:
        records = self.run("MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS cnt")
        return {r["t"]: r["cnt"] for r in records}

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

    # ---------- 批量加载 ----------

    def load_envelopes(
        self, envelopes: Iterable[dict[str, Any]], batch_size: int = 500
    ) -> dict[str, int]:
        """批量加载 envelope 流（entity 先行、relation 后行——两遍保证端点就绪）。"""
        envelopes = list(envelopes)
        entities = [e for e in envelopes if e["kind"] == "entity"]
        relations = [e for e in envelopes if e["kind"] == "relation"]
        stats = {"entities": 0, "relations": 0}

        for start in range(0, len(entities), batch_size):
            batch = entities[start : start + batch_size]
            with self._driver.session(database=self._database) as session:
                session.execute_write(self._write_entity_batch, batch)
            stats["entities"] += len(batch)

        for start in range(0, len(relations), batch_size):
            batch = relations[start : start + batch_size]
            with self._driver.session(database=self._database) as session:
                session.execute_write(self._write_relation_batch, batch)
            stats["relations"] += len(batch)

        logger.info("load_done", **stats)
        return stats

    @staticmethod
    def _flatten_record(record: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """envelope record → (去掉 name/start/end/provenance 的属性, provenance 展平)。"""
        record = dict(record)
        provenance = record.pop("provenance", {})
        props = {
            **record,
            "prov_source_id": provenance.get("source_id"),
            "prov_method": provenance.get("method"),
            "prov_confidence": provenance.get("confidence"),
        }
        return props, record

    @classmethod
    def _write_entity_batch(cls, tx: Any, batch: list[dict[str, Any]]) -> None:
        for envelope in batch:
            props, record = cls._flatten_record(envelope["record"])
            name = record.pop("name")
            tx.run(_ENTITY_CYPHER.format(label=envelope["label"]), name=name, props=props)

    @classmethod
    def _write_relation_batch(cls, tx: Any, batch: list[dict[str, Any]]) -> None:
        for envelope in batch:
            props, record = cls._flatten_record(envelope["record"])
            start = record.pop("start")
            end = record.pop("end")
            tx.run(
                _RELATION_CYPHER.format(
                    start_label=start["label"],
                    end_label=end["label"],
                    rel_type=envelope["type"],
                ),
                start_name=start["name"],
                end_name=end["name"],
                props=props,
            )


def build_repo_from_settings() -> Neo4jRepo:
    """从配置构造（连接失败抛异常由 CLI 提示）。"""
    from tcm_kg.core.settings import Neo4jSettings

    cfg = Neo4jSettings()
    return Neo4jRepo(
        uri=cfg.uri,
        user=cfg.user,
        password=cfg.password.get_secret_value(),
        database=cfg.database,
    )
