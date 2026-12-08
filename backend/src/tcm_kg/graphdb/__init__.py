"""graphdb：可插拔知识存储层（Neo4jRepo + 零许可 SQLiteGraphStore）。"""

from __future__ import annotations

from tcm_kg.graphdb.repo import VECTOR_INDEX_BY_LABEL, Neo4jRepo, build_repo_from_settings
from tcm_kg.graphdb.sqlite_store import SQLiteGraphStore


def build_store_from_settings() -> Neo4jRepo | SQLiteGraphStore:
    """按 TCM_STORAGE__BACKEND 选择 Neo4j 或零许可 SQLite 混合存储。"""
    from tcm_kg.core.settings import load_storage_settings

    storage = load_storage_settings()
    if storage.backend == "sqlite":
        return SQLiteGraphStore(storage.sqlite_path)
    return build_repo_from_settings()


__all__ = [
    "Neo4jRepo",
    "SQLiteGraphStore",
    "VECTOR_INDEX_BY_LABEL",
    "build_repo_from_settings",
    "build_store_from_settings",
]
