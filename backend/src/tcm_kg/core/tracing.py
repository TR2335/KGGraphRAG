"""Langfuse 追踪（B6.2/B6.3）。

- Langfuse 服务通过 `make up-observability`（compose profile）启动；
- SDK 读取标准环境变量 LANGFUSE_HOST / LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY；
- 未安装或未配置时安全降级为 None，不阻断主流程；
- LLM 调用统一封装埋点在 Phase E（E3）接入。
"""

import os
from functools import lru_cache
from typing import TYPE_CHECKING

from tcm_kg.core.logging import get_logger

if TYPE_CHECKING:
    from langfuse import Langfuse

logger = get_logger(__name__)


@lru_cache(maxsize=1)
def get_tracer() -> "Langfuse | None":
    """返回已初始化的 Langfuse 客户端；未安装/未配置时返回 None（安全降级）。"""
    try:
        from langfuse import Langfuse
    except ImportError:
        logger.info("langfuse_sdk_not_installed")
        return None
    if not os.environ.get("LANGFUSE_PUBLIC_KEY") or not os.environ.get("LANGFUSE_SECRET_KEY"):
        logger.info("langfuse_not_configured_tracing_skipped")
        return None
    try:
        return Langfuse()
    except Exception as exc:
        logger.warning("langfuse_init_failed", error=str(exc))
        return None


__all__ = ["get_tracer", "logger"]
