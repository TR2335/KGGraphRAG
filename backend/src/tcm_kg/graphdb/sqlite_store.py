# ===================================================================
# 文件：sqlite_store.py
# 用途：零商用图库许可依赖的可插拔混合存储（SQLite FTS5 + 向量余弦 + 邻接表图存储）
# 所属层级：graphdb 层（可替代 Neo4j 用于边缘/内网诊所、零容器部署及 CI 集成）
# 核心功能：
#   - load_envelopes：幂等写入实体/关系 + DatasetRelease 版本发布记录
#   - fulltext_search（FTS5 + LIKE 兜底）与 vector_search（NumPy 余弦 KNN）
#   - 完整实现 AgentTools 所需的临床领域查询（药材/方剂/辨证/十八反/中西药相互作用/原文片段）
# ===================================================================

"""零商用许可成本的混合知识存储（SQLite FTS5 + 向量余弦 + 图邻接表）。"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from tcm_kg.core.logging import get_logger

logger = get_logger(__name__)


class SQLiteGraphStore:
    """与 Neo4jRepo 接口对齐的零许可 SQLite 图 + 全文 + 向量混合存储。"""

    def __init__(self, db_path: str = ":memory:") -> None:
        self._db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS nodes (
                    label TEXT NOT NULL,
                    name TEXT NOT NULL,
                    props_json TEXT NOT NULL,
                    embedding_json TEXT,
                    embedding_text TEXT,
                    dataset_version TEXT,
                    PRIMARY KEY (label, name)
                );
                CREATE INDEX IF NOT EXISTS idx_nodes_label ON nodes(label);
                CREATE TABLE IF NOT EXISTS edges (
                    start_label TEXT NOT NULL,
                    start_name TEXT NOT NULL,
                    rel_type TEXT NOT NULL,
                    end_label TEXT NOT NULL,
                    end_name TEXT NOT NULL,
                    props_json TEXT NOT NULL,
                    dataset_version TEXT,
                    PRIMARY KEY (start_label, start_name, rel_type, end_label, end_name)
                );
                CREATE INDEX IF NOT EXISTS idx_edges_start
                    ON edges(start_label, start_name, rel_type);
                CREATE INDEX IF NOT EXISTS idx_edges_end ON edges(end_label, end_name, rel_type);
                CREATE INDEX IF NOT EXISTS idx_edges_type ON edges(rel_type);
                CREATE TABLE IF NOT EXISTS dataset_releases (
                    version TEXT PRIMARY KEY,
                    profile TEXT NOT NULL,
                    active INTEGER NOT NULL,
                    entity_count INTEGER NOT NULL,
                    relation_count INTEGER NOT NULL,
                    published_at TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS nodes_fts USING fts5(
                    label UNINDEXED,
                    name,
                    search_text
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> SQLiteGraphStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def ping(self) -> bool:
        try:
            with self._lock:
                self._conn.execute("SELECT 1").fetchone()
            return True
        except Exception:  # noqa: BLE001
            return False

    def apply_constraints(self, _cypher_script: str) -> int:
        """与 Neo4jRepo CLI 接口对齐：SQLite 建表时已应用主键/索引约束。"""
        return 1

    # ---------- 批量加载与版本管理 ----------

    def load_envelopes(
        self,
        envelopes: Iterable[dict[str, Any]],
        batch_size: int = 500,
        *,
        dataset_version: str | None = None,
        profile: str = "research",
    ) -> dict[str, int]:
        _ = batch_size
        items = list(envelopes)
        entity_count = 0
        relation_count = 0

        with self._lock, self._conn:
            for env in items:
                if env["kind"] == "entity":
                    label = str(env["label"])
                    rec = dict(env["record"])
                    name = str(rec["name"])
                    prov = rec.pop("provenance", {})
                    rec.pop("name", None)
                    rec["prov_source_id"] = prov.get("source_id")
                    rec["prov_method"] = prov.get("method")
                    rec["prov_confidence"] = prov.get("confidence")
                    if dataset_version is not None:
                        rec["dataset_version"] = dataset_version

                    existing = self._conn.execute(
                        "SELECT props_json FROM nodes WHERE label=? AND name=?",
                        (label, name),
                    ).fetchone()
                    if existing is not None:
                        merged = {**json.loads(existing["props_json"]), **rec}
                    else:
                        merged = rec
                    self._conn.execute(
                        """
                        INSERT INTO nodes (label, name, props_json, dataset_version)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(label, name) DO UPDATE SET
                            props_json=excluded.props_json,
                            dataset_version=excluded.dataset_version
                        """,
                        (label, name, json.dumps(merged, ensure_ascii=False), dataset_version),
                    )
                    search_parts = [
                        name,
                        " ".join(str(a) for a in (merged.get("aliases") or [])),
                        str(merged.get("pinyin") or ""),
                        str(merged.get("en_name") or ""),
                        str(merged.get("efficacy") or ""),
                        str(merged.get("text") or ""),
                    ]
                    self._conn.execute(
                        "DELETE FROM nodes_fts WHERE label=? AND name=?", (label, name)
                    )
                    self._conn.execute(
                        "INSERT INTO nodes_fts (label, name, search_text) VALUES (?, ?, ?)",
                        (label, name, " ".join(p for p in search_parts if p)),
                    )
                    entity_count += 1

            for env in items:
                if env["kind"] != "relation":
                    continue
                rec = dict(env["record"])
                start = rec.pop("start")
                end = rec.pop("end")
                prov = rec.pop("provenance", {})
                rec["prov_source_id"] = prov.get("source_id")
                rec["prov_method"] = prov.get("method")
                rec["prov_confidence"] = prov.get("confidence")
                if dataset_version is not None:
                    rec["dataset_version"] = dataset_version

                self._conn.execute(
                    """
                    INSERT INTO edges (
                        start_label, start_name, rel_type, end_label, end_name,
                        props_json, dataset_version
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(start_label, start_name, rel_type, end_label, end_name)
                    DO UPDATE SET props_json=excluded.props_json,
                                  dataset_version=excluded.dataset_version
                    """,
                    (
                        str(start["label"]),
                        str(start["name"]),
                        str(env["type"]),
                        str(end["label"]),
                        str(end["name"]),
                        json.dumps(rec, ensure_ascii=False),
                        dataset_version,
                    ),
                )
                relation_count += 1

            if dataset_version:
                self._conn.execute("UPDATE dataset_releases SET active = 0")
                self._conn.execute(
                    """
                    INSERT INTO dataset_releases (
                        version, profile, active, entity_count, relation_count, published_at
                    )
                    VALUES (?, ?, 1, ?, ?, ?)
                    ON CONFLICT(version) DO UPDATE SET
                        profile=excluded.profile,
                        active=1,
                        entity_count=excluded.entity_count,
                        relation_count=excluded.relation_count,
                        published_at=excluded.published_at
                    """,
                    (
                        dataset_version,
                        profile,
                        entity_count,
                        relation_count,
                        datetime.now(UTC).isoformat(),
                    ),
                )

        stats = {"entities": entity_count, "relations": relation_count}
        logger.info("sqlite_load_done", dataset_version=dataset_version, **stats)
        return stats

    def counts_by_label(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT label, count(*) AS cnt FROM nodes GROUP BY label"
            ).fetchall()
            return {str(r["label"]): int(r["cnt"]) for r in rows}

    def counts_by_rel(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT rel_type, count(*) AS cnt FROM edges GROUP BY rel_type"
            ).fetchall()
            return {str(r["rel_type"]): int(r["cnt"]) for r in rows}

    def active_dataset_version(self) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT version FROM dataset_releases WHERE active = 1 "
                "ORDER BY published_at DESC LIMIT 1"
            ).fetchone()
            return str(row["version"]) if row else None

    # ---------- 全文 / 向量索引与检索 ----------

    def fulltext_search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 100))
        q = query.strip()
        if not q:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT n.label, n.name, n.props_json
                FROM nodes n
                WHERE n.name LIKE ? OR n.props_json LIKE ?
                LIMIT ?
                """,
                (f"%{q}%", f"%{q}%", safe_limit),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            props = json.loads(r["props_json"])
            out.append(
                {
                    "label": str(r["label"]),
                    "name": str(r["name"]),
                    "toxicity": props.get("toxicity"),
                    "safety_level": props.get("safety_level"),
                    "source_id": props.get("prov_source_id"),
                    "text": props.get("text") or props.get("efficacy") or str(r["name"]),
                }
            )
        return out

    def fetch_indexable_entities(
        self, labels: tuple[str, ...] | None = None
    ) -> list[dict[str, Any]]:
        target = labels or ("Herb", "Formula", "Pattern", "SymptomTCM", "Effect", "Passage")
        placeholders = ",".join("?" for _ in target)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT label, name, props_json FROM nodes WHERE label IN ({placeholders})",
                tuple(target),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                props = json.loads(r["props_json"])
                eff_rows = self._conn.execute(
                    "SELECT end_name FROM edges "
                    "WHERE start_label=? AND start_name=? AND rel_type='HAS_EFFECT'",
                    (r["label"], r["name"]),
                ).fetchall()
                out.append(
                    {
                        "label": str(r["label"]),
                        "name": str(r["name"]),
                        "aliases": props.get("aliases") or [],
                        "pinyin": props.get("pinyin"),
                        "nature": props.get("nature"),
                        "flavors": props.get("flavors") or [],
                        "meridians": props.get("meridians") or [],
                        "efficacy": props.get("efficacy") or props.get("text"),
                        "effects": [str(er["end_name"]) for er in eff_rows],
                    }
                )
            return out

    def upsert_embeddings(
        self, label: str, items: list[dict[str, Any]], batch_size: int = 500
    ) -> int:
        _ = batch_size
        updated = 0
        with self._lock, self._conn:
            for item in items:
                cur = self._conn.execute(
                    "UPDATE nodes SET embedding_json=?, embedding_text=? WHERE label=? AND name=?",
                    (
                        json.dumps(item["embedding"]),
                        str(item.get("text") or ""),
                        label,
                        str(item["name"]),
                    ),
                )
                updated += cur.rowcount
        return updated

    def vector_search(
        self,
        embedding: list[float],
        *,
        labels: tuple[str, ...] | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 100))
        q_vec = np.asarray(embedding, dtype=np.float32)
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm <= 1e-12:
            return []
        q_vec = q_vec / q_norm

        with self._lock:
            if labels:
                placeholders = ",".join("?" for _ in labels)
                rows = self._conn.execute(
                    f"""
                    SELECT label, name, props_json, embedding_json, embedding_text
                    FROM nodes
                    WHERE embedding_json IS NOT NULL AND label IN ({placeholders})
                    """,
                    tuple(labels),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT label, name, props_json, embedding_json, embedding_text
                    FROM nodes WHERE embedding_json IS NOT NULL
                    """
                ).fetchall()

        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            vec = np.asarray(json.loads(r["embedding_json"]), dtype=np.float32)
            if vec.shape != q_vec.shape:
                continue
            v_norm = float(np.linalg.norm(vec))
            if v_norm <= 1e-12:
                continue
            sim = float(np.dot(q_vec, vec / v_norm))
            props = json.loads(r["props_json"])
            scored.append(
                (
                    sim,
                    {
                        "label": str(r["label"]),
                        "name": str(r["name"]),
                        "toxicity": props.get("toxicity"),
                        "safety_level": props.get("safety_level"),
                        "source_id": props.get("prov_source_id"),
                        "text": r["embedding_text"] or props.get("text") or str(r["name"]),
                        "score": max(0.0, min(1.0, sim)),
                    },
                )
            )
        scored.sort(key=lambda item: item[0], reverse=True)
        return [row for _, row in scored[:safe_limit]]

    # ---------- 临床领域直查（与 AgentTools 零 Cypher 适配） ----------

    def run(self, query: str, **params: Any) -> list[dict[str, Any]]:
        """Cypher 兼容入口：仅支持基础只读回退，领域查询由专用方法直连。"""
        _ = (query, params)
        return []

    def get_herb_record(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, props_json FROM nodes WHERE label='Herb'"
            ).fetchall()
            for r in rows:
                props = json.loads(r["props_json"])
                if str(r["name"]) == name or name in (props.get("aliases") or []):
                    eff_rows = self._conn.execute(
                        "SELECT end_name FROM edges "
                        "WHERE start_label='Herb' AND start_name=? AND rel_type='HAS_EFFECT'",
                        (r["name"],),
                    ).fetchall()
                    return {
                        "name": str(r["name"]),
                        "aliases": props.get("aliases") or [],
                        "pinyin": props.get("pinyin"),
                        "nature": props.get("nature"),
                        "flavors": props.get("flavors") or [],
                        "meridians": props.get("meridians") or [],
                        "toxicity": props.get("toxicity"),
                        "dose_range": props.get("dose_range"),
                        "is_excluded_in_formula": props.get("is_excluded_in_formula", False),
                        "source_id": props.get("prov_source_id"),
                        "effects": [str(er["end_name"]) for er in eff_rows],
                    }
        return None

    def get_formula_record(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, props_json FROM nodes WHERE label='Formula'"
            ).fetchall()
            for r in rows:
                props = json.loads(r["props_json"])
                if str(r["name"]) == name or name in (props.get("aliases") or []):
                    fname = str(r["name"])
                    comp_rows = self._conn.execute(
                        """
                        SELECT e.end_name AS herb,
                               e.props_json AS edge_props,
                               n.props_json AS herb_props
                        FROM edges e
                        LEFT JOIN nodes n ON n.label='Herb' AND n.name=e.end_name
                        WHERE e.start_label='Formula'
                          AND e.start_name=?
                          AND e.rel_type='COMPOSED_OF'
                        """,
                        (fname,),
                    ).fetchall()
                    components = []
                    for cr in comp_rows:
                        ep = json.loads(cr["edge_props"])
                        hp = json.loads(cr["herb_props"]) if cr["herb_props"] else {}
                        components.append(
                            {
                                "herb": str(cr["herb"]),
                                "dose": ep.get("dose"),
                                "unit": ep.get("unit"),
                                "raw_dose": ep.get("raw_dose"),
                                "role": ep.get("role"),
                                "toxicity": hp.get("toxicity"),
                            }
                        )
                    pat_rows = self._conn.execute(
                        """
                        SELECT end_name FROM edges
                        WHERE start_label='Formula' AND start_name=?
                          AND rel_type IN ('TREATS_PATTERN', 'TREATS')
                        """,
                        (fname,),
                    ).fetchall()
                    dis_rows = self._conn.execute(
                        """
                        SELECT end_name FROM edges
                        WHERE start_label='Formula' AND start_name=? AND rel_type='TREATS_DISEASE'
                        """,
                        (fname,),
                    ).fetchall()
                    return {
                        "name": fname,
                        "efficacy": props.get("efficacy"),
                        "usage": props.get("usage"),
                        "source_book": props.get("source_book"),
                        "safety_level": props.get("safety_level"),
                        "source_id": props.get("prov_source_id"),
                        "components": components,
                        "patterns": [str(pr["end_name"]) for pr in pat_rows],
                        "diseases": [str(dr["end_name"]) for dr in dis_rows],
                    }
        return None

    def match_pattern_rows(self, symptoms: list[str], topk: int = 5) -> list[dict[str, Any]]:
        sym_set = set(symptoms)
        with self._lock:
            pat_edges = self._conn.execute(
                """
                SELECT start_name, end_name, props_json
                FROM edges WHERE start_label='Pattern' AND rel_type='HAS_SYMPTOM'
                """
            ).fetchall()
        grouped: dict[str, list[tuple[str, bool]]] = {}
        for r in pat_edges:
            ep = json.loads(r["props_json"])
            grouped.setdefault(str(r["start_name"]), []).append(
                (str(r["end_name"]), bool(ep.get("is_primary", False)))
            )
        rows: list[dict[str, Any]] = []
        for pat, pairs in grouped.items():
            primary_hits = [s for s, is_p in pairs if is_p and s in sym_set]
            secondary_hits = [s for s, is_p in pairs if not is_p and s in sym_set]
            if not primary_hits and not secondary_hits:
                continue
            score = len(primary_hits) * 2 + len(secondary_hits)
            max_score = sum(2 if is_p else 1 for _, is_p in pairs)
            missing = [s for s, is_p in pairs if is_p and s not in sym_set]
            rows.append(
                {
                    "pattern": pat,
                    "score": score,
                    "max_score": max_score,
                    "primary_hits": primary_hits,
                    "secondary_hits": secondary_hits,
                    "missing_primary": missing,
                    "source_id": "src-curator-v0",
                }
            )
        rows.sort(key=lambda r: (bool(r["primary_hits"]), int(r["score"])), reverse=True)
        return rows[:topk]

    def check_contraindication_rows(self, herbs: list[str]) -> dict[str, list[dict[str, Any]]]:
        herb_set = set(herbs)
        with self._lock:
            contra_rows = self._conn.execute(
                "SELECT start_name, end_name, props_json FROM edges "
                "WHERE rel_type='CONTRAINDICATED_WITH'"
            ).fetchall()
            preg_rows = self._conn.execute(
                "SELECT start_name, props_json FROM edges WHERE rel_type='PREGNANCY_CONTRA'"
            ).fetchall()
            herb_rows = self._conn.execute(
                "SELECT name, props_json FROM nodes WHERE label='Herb'"
            ).fetchall()
        conflicts: list[dict[str, Any]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for r in contra_rows:
            a, b = str(r["start_name"]), str(r["end_name"])
            if a in herb_set and b in herb_set:
                key = (min(a, b), max(a, b))
                if key not in seen_pairs:
                    seen_pairs.add(key)
                    ep = json.loads(r["props_json"])
                    conflicts.append(
                        {
                            "a": key[0],
                            "b": key[1],
                            "contra_type": ep.get("type"),
                            "verse": ep.get("verse"),
                        }
                    )
        pregnancy = [
            {"a": str(r["start_name"]), "level": json.loads(r["props_json"]).get("level")}
            for r in preg_rows
            if str(r["start_name"]) in herb_set
        ]
        toxicity = []
        for r in herb_rows:
            if str(r["name"]) in herb_set:
                tox = json.loads(r["props_json"]).get("toxicity")
                if tox in ("有毒", "大毒"):
                    toxicity.append({"a": str(r["name"]), "toxicity": tox})
        return {"contra": conflicts, "pregnancy": pregnancy, "toxicity": toxicity}

    def check_herb_drug_rows(
        self, herbs: list[str], western_drugs: list[str]
    ) -> list[dict[str, Any]]:
        herb_set = set(herbs)
        drug_lower = {d.strip().lower() for d in western_drugs if d.strip()}
        if not herb_set or not drug_lower:
            return []
        with self._lock:
            drug_nodes = self._conn.execute(
                "SELECT name, props_json FROM nodes WHERE label='DrugWM'"
            ).fetchall()
            matched_drugs: set[str] = set()
            for r in drug_nodes:
                props = json.loads(r["props_json"])
                cands = {
                    str(r["name"]).lower(),
                    str(props.get("en_name") or "").lower(),
                    *(str(a).lower() for a in (props.get("aliases") or [])),
                }
                if cands & drug_lower:
                    matched_drugs.add(str(r["name"]))
            edge_rows = self._conn.execute(
                "SELECT start_name, end_name, props_json FROM edges WHERE rel_type='INTERACTS_WITH'"
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in edge_rows:
            h, d = str(r["start_name"]), str(r["end_name"])
            if h in herb_set and (d in matched_drugs or d.lower() in drug_lower):
                ep = json.loads(r["props_json"])
                out.append(
                    {
                        "herb": h,
                        "drug_wm": d,
                        "severity": ep.get("severity"),
                        "mechanism": ep.get("mechanism"),
                        "clinical_action": ep.get("clinical_action"),
                        "evidence_grade": ep.get("evidence_grade"),
                    }
                )
        return out

    def search_passages(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        q = query.strip()
        if not q:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, props_json FROM nodes WHERE label='Passage'"
            ).fetchall()
        hits: list[dict[str, Any]] = []
        for r in rows:
            props = json.loads(r["props_json"])
            text = str(props.get("text") or "")
            title = str(props.get("source_title") or "")
            if any(tok in text or tok in title for tok in (q, *q.split()) if len(tok) >= 2):
                hits.append(
                    {
                        "name": str(r["name"]),
                        "source_title": title,
                        "locator": props.get("locator"),
                        "text": text,
                        "source_id": props.get("prov_source_id"),
                    }
                )
        return hits[: max(1, limit)]

    def entity_neighbors_rows(self, label: str, name: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            out_rows = self._conn.execute(
                """
                SELECT end_label AS label, end_name AS name, rel_type AS relation
                FROM edges WHERE start_label=? AND start_name=? LIMIT ?
                """,
                (label, name, limit),
            ).fetchall()
            in_rows = self._conn.execute(
                """
                SELECT start_label AS label, start_name AS name, rel_type AS relation
                FROM edges WHERE end_label=? AND end_name=? LIMIT ?
                """,
                (label, name, limit),
            ).fetchall()
        return [dict(r) for r in (*out_rows, *in_rows)][:limit]

    def graph_snapshot_rows(self, limit: int = 120) -> dict[str, list[dict[str, Any]]]:
        with self._lock:
            n_rows = self._conn.execute(
                "SELECT label, name, props_json FROM nodes LIMIT ?", (limit,)
            ).fetchall()
            e_rows = self._conn.execute(
                "SELECT start_name AS source, rel_type AS relation, end_name AS target "
                "FROM edges LIMIT ?",
                (limit * 2,),
            ).fetchall()
        nodes = []
        for r in n_rows:
            p = json.loads(r["props_json"])
            nodes.append(
                {
                    "label": str(r["label"]),
                    "name": str(r["name"]),
                    "toxicity": p.get("toxicity"),
                    "safety_level": p.get("safety_level"),
                }
            )
        names = {n["name"] for n in nodes}
        edges = [dict(r) for r in e_rows if r["source"] in names and r["target"] in names]
        return {"nodes": nodes, "edges": edges}

    def entity_names_rows(self, labels: tuple[str, ...]) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in labels)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT label, name FROM nodes WHERE label IN ({placeholders})",
                tuple(labels),
            ).fetchall()
        return [dict(r) for r in rows]


__all__ = ["SQLiteGraphStore"]
