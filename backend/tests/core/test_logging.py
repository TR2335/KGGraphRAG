"""日志与追踪降级单测（B6）。"""

import pytest

from tcm_kg.core.logging import get_logger, setup_logging
from tcm_kg.core.tracing import get_tracer


def test_setup_logging_dev_and_json_modes() -> None:
    setup_logging(dev=True)
    logger = get_logger("tcm.test")
    logger.info("logging_ok", value=1)
    setup_logging(dev=False, level="WARNING")
    logger.warning("json_mode_ok")


def test_tracer_degrades_gracefully_without_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """未配置 LANGFUSE_* 密钥时安全降级为 None，不抛异常。"""
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    get_tracer.cache_clear()
    assert get_tracer() is None
