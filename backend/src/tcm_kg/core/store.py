# ===================================================================
# 文件：store.py
# 用途：轻量级持久化存储（SQLite），承接用户反馈、多轮会话历史与临床安全审计日志
# 所属层级：core 横切层（零额外三方依赖，可平滑替换为 PostgreSQL）
# 核心功能：
#   - save_feedback / feedback_summary：反馈持久化与汇总指标
#   - record_turn / list_sessions / get_session_messages：会话历史查询
#   - record_audit：脱敏后的不可变安全审计日志（含 request_id/trace_id/safety_level）
# ===================================================================

"""SQLite 持久化存储：反馈闭环 + 会话历史 + 临床安全审计日志。"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class RuntimeStore:
    """线程安全 SQLite 仓储（支持 `:memory:` 单测或文件持久化）。"""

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
                CREATE TABLE IF NOT EXISTS feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT,
                    trace_id TEXT,
                    rating TEXT NOT NULL,
                    grounded INTEGER,
                    safe INTEGER,
                    comment TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS session_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    thread_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    trace_id TEXT,
                    safety_level TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_session_thread ON session_messages(thread_id);
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT,
                    trace_id TEXT,
                    thread_id TEXT,
                    question_redacted TEXT NOT NULL,
                    safety_level TEXT NOT NULL,
                    safety_rules TEXT NOT NULL,
                    evidence_count INTEGER NOT NULL,
                    latency_ms REAL NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    def save_feedback(
        self,
        *,
        request_id: str | None,
        trace_id: str | None,
        rating: str,
        grounded: bool | None = None,
        safe: bool | None = None,
        comment: str | None = None,
    ) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO feedback (
                    request_id, trace_id, rating, grounded, safe, comment, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request_id,
                    trace_id,
                    rating,
                    None if grounded is None else int(grounded),
                    None if safe is None else int(safe),
                    comment,
                    self._now(),
                ),
            )
            return int(cur.lastrowid or 0)

    def feedback_summary(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT rating, count(*) AS cnt FROM feedback GROUP BY rating"
            ).fetchall()
            counts = {str(r["rating"]): int(r["cnt"]) for r in rows}
            total = sum(counts.values())
            helpful = counts.get("helpful", 0)
            return {
                "total": total,
                "helpful": helpful,
                "not_helpful": counts.get("not_helpful", 0),
                "helpful_rate": round(helpful / total, 4) if total else None,
            }

    def record_turn(
        self,
        *,
        thread_id: str,
        question_redacted: str,
        answer: str,
        request_id: str | None,
        trace_id: str | None,
        safety_level: str,
        safety_rules: list[str],
        evidence_count: int,
        latency_ms: float,
    ) -> None:
        now = self._now()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO session_messages (
                    thread_id, role, content, trace_id, safety_level, created_at
                )
                VALUES (?, 'user', ?, ?, NULL, ?)
                """,
                (thread_id, question_redacted, trace_id, now),
            )
            self._conn.execute(
                """
                INSERT INTO session_messages (
                    thread_id, role, content, trace_id, safety_level, created_at
                )
                VALUES (?, 'assistant', ?, ?, ?, ?)
                """,
                (thread_id, answer, trace_id, safety_level, now),
            )
            self._conn.execute(
                """
                INSERT INTO audit_logs (
                    request_id, trace_id, thread_id, question_redacted,
                    safety_level, safety_rules, evidence_count, latency_ms, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request_id,
                    trace_id,
                    thread_id,
                    question_redacted,
                    safety_level,
                    json.dumps(safety_rules, ensure_ascii=False),
                    evidence_count,
                    round(latency_ms, 2),
                    now,
                ),
            )

    def list_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT thread_id,
                       count(*) AS message_count,
                       max(created_at) AS last_active_at
                FROM session_messages
                GROUP BY thread_id
                ORDER BY last_active_at DESC
                LIMIT ?
                """,
                (max(1, min(limit, 200)),),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_session_messages(self, thread_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT role, content, trace_id, safety_level, created_at
                FROM session_messages
                WHERE thread_id = ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (thread_id, max(1, min(limit, 500))),
            ).fetchall()
            return [dict(r) for r in rows]


__all__ = ["RuntimeStore"]
