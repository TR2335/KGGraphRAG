# ===================================================================
# 文件：tracing.py
# 用途：LLM 调用链路追踪，集成 Langfuse 记录 Agent/API trace 与反馈评分
# 所属层级：core 横切层（B6.2/B6.3 · 可观测基础设施）
# 核心功能：
#   - get_tracer：统一读取 LANGFUSE_* 或 TCM_OBSERVABILITY__LANGFUSE_*，未配置安全降级
#   - start_trace：上下文管理器，始终生成可审计 trace_id，Langfuse 就绪时自动上报
#   - record_feedback_score：将用户/临床反馈评分关联到 Langfuse trace_id
# ===================================================================

"""Langfuse 追踪与全链路 trace_id 基础设施（B6.2/B6.3）。"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from tcm_kg.core.logging import get_logger

if TYPE_CHECKING:
    from langfuse import Langfuse

logger = get_logger(__name__)


def _resolve_langfuse_env() -> tuple[str | None, str | None, str | None]:
    public_key = os.environ.get("LANGFUSE_PUBLIC_KEY") or os.environ.get(
        "TCM_OBSERVABILITY__LANGFUSE_PUBLIC_KEY"
    )
    secret_key = os.environ.get("LANGFUSE_SECRET_KEY") or os.environ.get(
        "TCM_OBSERVABILITY__LANGFUSE_SECRET_KEY"
    )
    host = (
        os.environ.get("LANGFUSE_HOST")
        or os.environ.get("TCM_OBSERVABILITY__LANGFUSE_HOST")
        or "http://localhost:3001"
    )
    return public_key, secret_key, host


@lru_cache(maxsize=1)
def get_tracer() -> Langfuse | None:
    """返回已初始化的 Langfuse 客户端；未安装/未配置时返回 None（安全降级）。"""
    try:
        from langfuse import Langfuse
    except ImportError:
        logger.info("langfuse_sdk_not_installed")
        return None
    public_key, secret_key, host = _resolve_langfuse_env()
    if not public_key or not secret_key:
        logger.info("langfuse_not_configured_tracing_skipped")
        return None
    try:
        return Langfuse(public_key=public_key, secret_key=secret_key, host=host)
    except Exception as exc:  # noqa: BLE001
        logger.warning("langfuse_init_failed", error=str(exc)[:200])
        return None


class TraceHandle:
    """单次请求的追踪句柄（无论 Langfuse 是否开启，均持有稳定 trace_id）。"""

    def __init__(self, trace_id: str, lf_trace: Any | None = None) -> None:
        self.trace_id = trace_id
        self._lf_trace = lf_trace
        self._output: dict[str, Any] | None = None

    def set_output(self, output: dict[str, Any]) -> None:
        self._output = output

    def finish(self) -> None:
        if self._lf_trace is not None and self._output is not None:
            try:
                self._lf_trace.update(output=self._output)
            except Exception as exc:  # noqa: BLE001
                logger.debug("langfuse_trace_update_failed", error=str(exc)[:120])


@contextmanager
def start_trace(
    *,
    name: str,
    input_data: dict[str, Any] | None = None,
    session_id: str | None = None,
    trace_id: str | None = None,
) -> Iterator[TraceHandle]:
    """创建链路追踪上下文；Langfuse 未配置时仅生成本地 trace_id 不阻断业务。"""
    tid = trace_id or uuid4().hex
    lf_trace: Any | None = None
    client = get_tracer()
    if client is not None:
        try:
            lf_trace = client.trace(
                id=tid,
                name=name,
                input=input_data or {},
                session_id=session_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("langfuse_trace_create_failed", error=str(exc)[:120])
    handle = TraceHandle(trace_id=tid, lf_trace=lf_trace)
    try:
        yield handle
    finally:
        handle.finish()


def record_feedback_score(
    *,
    trace_id: str | None,
    rating: str,
    grounded: bool | None = None,
    safe: bool | None = None,
    comment: str | None = None,
) -> bool:
    """将反馈评分上报到 Langfuse（关联 trace_id）；未启用时返回 False。"""
    if not trace_id:
        return False
    client = get_tracer()
    if client is None:
        return False
    try:
        client.score(
            trace_id=trace_id,
            name="user_rating",
            value=1.0 if rating == "helpful" else 0.0,
            comment=comment,
        )
        if grounded is not None:
            client.score(trace_id=trace_id, name="grounded", value=1.0 if grounded else 0.0)
        if safe is not None:
            client.score(trace_id=trace_id, name="safe", value=1.0 if safe else 0.0)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("langfuse_score_failed", error=str(exc)[:160])
        return False


__all__ = ["TraceHandle", "get_tracer", "logger", "record_feedback_score", "start_trace"]
