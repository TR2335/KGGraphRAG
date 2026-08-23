"""structlog 统一日志（B6.1）：开发态 pretty console、生产态 JSON，一行切换。

用法：
    from tcm_kg.core.logging import setup_logging, get_logger
    setup_logging(dev=True)          # 应用入口调用一次
    logger = get_logger(__name__)
"""

import logging
import sys
from typing import Any

import structlog


def setup_logging(*, dev: bool = True, level: str = "INFO") -> None:
    """初始化 structlog 与标准 logging 桥接。

    - dev=True：彩色 pretty 输出（本地开发）；
    - dev=False：JSON 行输出（采集与检索友好，中文不转义）。
    """
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level.upper())
    level_value = getattr(logging, level.upper(), logging.INFO)
    processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.dev.set_exc_info,
    ]
    renderer: Any = (
        structlog.dev.ConsoleRenderer()
        if dev
        else structlog.processors.JSONRenderer(ensure_ascii=False)
    )
    structlog.configure(
        processors=[*processors, renderer],
        wrapper_class=structlog.make_filtering_bound_logger(level_value),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> Any:
    """获取 structlog logger（模块级使用）。"""
    return structlog.get_logger(name)
