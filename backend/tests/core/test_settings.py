"""配置层单测（B5.3）：默认值正确、缺必填报错清晰。"""

import os
from collections.abc import Iterator

import pytest
from pydantic import ValidationError

from tcm_kg.core.settings import Settings

_REQUIRED_ENV = {
    "TCM_LLM__BASE_URL": "https://api.example.com/v1",
    "TCM_LLM__API_KEY": "sk-test",
    "TCM_LLM__MODEL": "test-model",
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """隔离环境：清除 TCM_* 环境变量与 .env 影响，保证用例确定性。"""
    for var in [v for v in os.environ if v.startswith("TCM_")]:
        monkeypatch.delenv(var, raising=False)
    yield


def _set_required(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in _REQUIRED_ENV.items():
        monkeypatch.setenv(key, value)


def _settings() -> Settings:
    """构造 Settings 并显式忽略 .env 文件（保证用例确定性）。"""
    return Settings(_env_file=None)  # type: ignore[call-arg]


def test_settings_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required(monkeypatch)
    settings = _settings()
    assert settings.llm.api_key.get_secret_value() == "sk-test"
    assert settings.llm.model == "test-model"


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认值：Neo4j 本地 docker、本地 bge-m3 1024 维、并发 5。"""
    _set_required(monkeypatch)
    settings = _settings()
    assert settings.neo4j.uri == "bolt://localhost:7687"
    assert settings.neo4j.password.get_secret_value() == "tcmkg-dev-password"
    assert settings.embedding.model_name == r"C:\Users\YX66v\Desktop\Model\bge-m3"
    assert settings.embedding.dim == 1024
    assert settings.pipeline.llm_concurrency == 5
    assert settings.api.cors_origins == ["http://localhost:3000"]


def test_settings_nested_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required(monkeypatch)
    monkeypatch.setenv("TCM_NEO4J__URI", "bolt://neo4j:7687")
    monkeypatch.setenv("TCM_EMBEDDING__DEVICE", "cuda")
    settings = _settings()
    assert settings.neo4j.uri == "bolt://neo4j:7687"
    assert settings.embedding.device == "cuda"


def test_settings_missing_required_reports_field(monkeypatch: pytest.MonkeyPatch) -> None:
    """B5.3 验收：删除必填配置，报错必须指明缺失项。"""
    for key in _REQUIRED_ENV:
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ValidationError) as exc_info:
        _settings()
    message = str(exc_info.value)
    for missing in ("api_key", "base_url", "model"):
        assert missing in message
